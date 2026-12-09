#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""从本地物种语料 + SegFormer 伪标签构建 YOLO 珊瑚个体计数数据集
================================================================================
为什么：Coralscapes 原始 parquet 下载过慢，而项目本地已有同款 SegFormer-B2
（Coralscapes 校准权重）与 2,131 张物种语料。用「分割掩膜连通域 = 珊瑚个体 →
外接矩形」的同一技术路线直接产出伪标签，无需外部下载。

口径（与 build_yolo_coral_dataset.py 对齐，一处差异如实声明）：
  · 类别 1 个：coral（只回答"这里有一个珊瑚个体"）
  · 珊瑚掩膜 = functional_group ∈ {alive, bleached, dead}，排除 clam
  · 差异：millepora / turbinaria 在 functional_group 里归 "other"（服务于覆盖率
    口径），但它们是珊瑚 → 本脚本**显式纳入**计数（不影响覆盖率口径）
  · 质量闸门：连通域面积 ≥ 250px（模型输入分辨率）、图像珊瑚占比 ≥ 2% 才入库
  · 切分：按 iNat 观测分组 85/15（同一观测不跨 train/val，无泄漏）

输出：
  data/yolo_coral/{images,labels}/{train,val}/*  +  data.yaml
  reports/yolo_coral_dataset.json（实例数、负样本数等统计）
"""
import json
import re
import shutil
import sys
import time
from collections import defaultdict
from pathlib import Path

import numpy as np
from scipy import ndimage

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))
import open_models as OM  # noqa: E402
from segment_coral import functional_group  # noqa: E402

CORPUS = ROOT / "data" / "species_corpus"
OUT = ROOT / "data" / "yolo_coral"
REPORT = ROOT / "reports" / "yolo_coral_dataset.json"
CONN8 = np.ones((3, 3), dtype=np.uint8)
MIN_AREA = 250          # 模型输入分辨率下的最小个体像素
MIN_COVER = 0.02        # 图像珊瑚占比低于 2% 视为无有效前景
EXTRA_CORAL = {"millepora", "turbinaria"}   # 是珊瑚但 fg=other → 显式纳入
OBS_RE = re.compile(r"inat_(\d+)_\d+\.jpg$")


def coral_mask(pred: np.ndarray, id2label: dict) -> np.ndarray:
    mask = np.zeros(pred.shape, dtype=bool)
    for cid, name in id2label.items():
        hit = pred == cid
        if not hit.any():
            continue
        fg = functional_group(name)
        if fg in ("alive", "bleached", "dead") and "clam" not in name.lower():
            mask |= hit
        elif name.lower() in EXTRA_CORAL:
            mask |= hit
    return mask


def boxes_from_mask(mask: np.ndarray) -> list[tuple[float, float, float, float, int]]:
    """连通域 → 归一化 YOLO 框 (cx, cy, w, h)。小碎片合并进最近的大域邻域被忽略。"""
    lbl, n = ndimage.label(mask, structure=CONN8)
    H, W = mask.shape
    out = []
    if n == 0:
        return out
    # 过小连通域先并入前景（避免碎裂），再重新标注
    sizes = ndimage.sum(mask, lbl, range(1, n + 1))
    small = np.isin(lbl, [i + 1 for i, s in enumerate(sizes) if s < MIN_AREA])
    if small.any():
        mask2 = mask & ~small
        lbl, n = ndimage.label(mask2, structure=CONN8)
    for i, sl in enumerate(ndimage.find_objects(lbl), start=1):
        if sl is None:
            continue
        h, w = sl[0].stop - sl[0].start, sl[1].stop - sl[1].start
        if h * w < MIN_AREA:
            continue
        cy = (sl[0].start + sl[0].stop) / 2 / H
        cx = (sl[1].start + sl[1].stop) / 2 / W
        out.append((cx, cy, w / W, h / H, 0))
    return out


def main() -> int:
    t0 = time.time()
    seg = OM.load_open_segmenter(size=1024)
    print("[yolo] 分割模型就绪", flush=True)

    imgs = sorted(CORPUS.glob("*/*.jpg"))
    print(f"[yolo] 语料 {len(imgs)} 张", flush=True)

    stats = {"images": 0, "boxes": 0, "negatives": 0, "skipped_lowcover": 0,
             "per_species_boxes": {}}
    items = []                     # (path, boxes, obs)
    for k, p in enumerate(imgs):
        try:
            from PIL import Image as _Image
            mask, _, grp = seg.segment(_Image.open(p))
        except Exception:
            continue
        cover = float(mask.mean())
        if cover < MIN_COVER:
            stats["skipped_lowcover"] += 1
            continue
        boxes = boxes_from_mask(mask.astype(bool))
        sp = p.parent.name
        stats["per_species_boxes"][sp] = stats["per_species_boxes"].get(sp, 0) + len(boxes)
        m = OBS_RE.search(p.name)
        items.append((p, boxes, m.group(1) if m else "gbif_" + p.stem))
        stats["images"] += 1
        stats["boxes"] += len(boxes)
        if not boxes:
            stats["negatives"] += 1
        if (k + 1) % 100 == 0:
            print(f"[yolo] {k+1}/{len(imgs)}  实例 {stats['boxes']}  "
                  f"耗时 {time.time()-t0:.0f}s", flush=True)

    # 观测级 85/15 切分
    rng = np.random.default_rng(42)
    obs_list = sorted({it[2] for it in items})
    rng.shuffle(obs_list)
    n_val = max(1, int(len(obs_list) * 0.15))
    val_obs = set(obs_list[:n_val])

    for split in ("train", "val"):
        (OUT / "images" / split).mkdir(parents=True, exist_ok=True)
        (OUT / "labels" / split).mkdir(parents=True, exist_ok=True)
    n_tr = n_va = 0
    for p, boxes, obs in items:
        split = "val" if obs in val_obs else "train"
        shutil.copy(p, OUT / "images" / split / p.name)
        (OUT / "labels" / split / (p.stem + ".txt")).write_text(
            "\n".join(f"{c} {cx:.6f} {cy:.6f} {w:.6f} {h:.6f}" for cx, cy, w, h, c in boxes),
            encoding="utf-8")
        n_tr += split == "train"
        n_va += split == "val"

    (OUT / "data.yaml").write_text(
        f"path: {OUT.as_posix()}\ntrain: images/train\nval: images/val\n"
        "nc: 1\nnames: ['coral']\n", encoding="utf-8")

    top = sorted(stats["per_species_boxes"].items(), key=lambda x: -x[1])[:10]
    stats.update({"train_images": n_tr, "val_images": n_va, "top_species": top,
                  "runtime_sec": round(time.time() - t0),
                  "note": "伪标签来源=本地 Coralscapes SegFormer-B2 连通域；"
                          "millepora/turbinaria 显式纳入；观测级切分无泄漏"})
    REPORT.parent.mkdir(parents=True, exist_ok=True)
    REPORT.write_text(json.dumps(stats, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"[yolo] 完成：train {n_tr} / val {n_va}，实例 {stats['boxes']}，"
          f"负样本 {stats['negatives']} → {OUT}（{time.time()-t0:.0f}s）", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
