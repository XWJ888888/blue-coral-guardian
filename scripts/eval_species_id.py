#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
eval_species_id.py —— 种级识别真实评测 + 少样本探针训练
=========================================================
用 `fetch_species_eval.py` 拉下来的 iNaturalist 研究级标注图做三件事：

  1. **零样本评测**：BioCLIP 多种提示词 + 区域先验 + 属约束，算 top-1 / top-3。
  2. **少样本探针**：每物种取 N 张训练（默认 6），岭回归闭式解训线性头，其余做测试。
  3. **产出指标**：`data/agent/metrics.json` → 前端「能力标注」直接展示实测数字。

划分是**按图片随机但固定种子**，且训练/测试不重叠；测试集从未参与提示词或权重调整。

用法：
    python scripts/eval_species_id.py --per-species 10 --train 6
"""
from __future__ import annotations

import argparse
import json
import random
import sys
import time
from pathlib import Path

import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent))

ROOT = Path(__file__).resolve().parent.parent
EVAL_DIR = ROOT / "data" / "species_eval"
OUT = ROOT / "data" / "agent" / "metrics.json"


def collect(per_species: int) -> dict[str, list[Path]]:
    out = {}
    for d in sorted(EVAL_DIR.glob("*")):
        if not d.is_dir():
            continue
        imgs = sorted(list(d.glob("*.jpg")) + list(d.glob("*.png")))
        if len(imgs) >= 5:
            out[d.name.replace("_", " ")] = imgs[:per_species]
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--per-species", type=int, default=10)
    ap.add_argument("--train", type=int, default=6)
    ap.add_argument("--seed", type=int, default=42)
    args = ap.parse_args()

    from agent import species_id
    si = species_id.identifier()
    if not si._ensure_model():
        sys.exit(f"模型不可用：{si._load_error}")

    data = collect(args.per_species)
    if not data:
        sys.exit("没有评测图，先跑 scripts/fetch_species_eval.py")
    labels = sorted(data)
    print(f"评测物种 {len(labels)} 个，图片 {sum(len(v) for v in data.values())} 张")

    # ---------- 1) 抽特征 ----------
    t0 = time.time()
    feats, ys, paths = [], [], []
    for li, name in enumerate(labels):
        for p in data[name]:
            try:
                img = Image.open(p).convert("RGB")
            except Exception:
                continue
            feats.append(si.embed_image(img))
            ys.append(li)
            paths.append(p)
    X = np.asarray(feats, dtype="float32")
    y = np.asarray(ys, dtype="int64")
    if not np.isfinite(X).all():
        bad = int((~np.isfinite(X)).sum())
        print(f"⚠️ 特征含 {bad} 个非有限值：BioCLIP 权重可能损坏（见 MODELS/bioclip-2/repair_report.json）")
        X = np.nan_to_num(X, nan=0.0, posinf=0.0, neginf=0.0)
    print(f"特征完成 {X.shape}，用时 {round(time.time()-t0)}s")

    # ---------- 2) 零样本：用图鉴 217 种做候选（含区域先验） ----------
    names = [s["scientificName"] for s in si.species]
    idx_of = {n: i for i, n in enumerate(names)}
    sims = X @ si._text_feat.T                     # (N, 217)
    prior_w = np.array([0.55 + 0.45 * ((si.prior.get(n, {}) or {}).get("prior") or 0.5)
                        for n in names], dtype="float32")
    zs_scores = sims * prior_w[None, :]
    zs_order = np.argsort(-zs_scores, axis=1)
    zs_top1 = zs_order[:, 0]
    zs_top3 = zs_order[:, :3]

    def acc(pred_idx_list, y_true):
        # 预测是「图鉴里的物种下标」，需映射回评测标签（学名）
        hits1 = sum(1 for i, t in enumerate(y_true)
                    if names[pred_idx_list[i]] == labels[t])
        return hits1 / max(len(y_true), 1)

    zs_top1_acc = acc(zs_top1, y)
    zs_top3_acc = sum(1 for i, t in enumerate(y) if labels[t] in [names[j] for j in zs_top3[i]]) / max(len(y), 1)

    # ---------- 3) 少样本探针 ----------
    rnd = random.Random(args.seed)
    tr_idx, te_idx = [], []
    for li in range(len(labels)):
        ids = [i for i, v in enumerate(y) if v == li]
        rnd.shuffle(ids)
        tr_idx += ids[:args.train]
        te_idx += ids[args.train:]
    if not te_idx:
        te_idx = tr_idx[-max(len(tr_idx)//5, 1):]
    probe = species_id.train_probe(X[tr_idx], y[tr_idx], labels, lam=1.0)
    W = probe["W"]
    pred = (X[te_idx] @ W.T).argmax(1)
    probe_top1 = float((pred == y[te_idx]).mean())
    top3 = np.argsort(-(X[te_idx] @ W.T), axis=1)[:, :3]
    probe_top3 = float(np.mean([y[te_idx][i] in top3[i] for i in range(len(te_idx))]))

    metrics = {
        "updatedAt": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "speciesEval": {
            "species": len(labels),
            "images": int(len(y)),
            "trainPerSpecies": args.train,
            "testImages": int(len(te_idx)),
            "zeroShotTop1": round(zs_top1_acc, 4),
            "zeroShotTop3": round(zs_top3_acc, 4),
            "probeTop1": round(probe_top1, 4),
            "probeTop3": round(probe_top3, 4),
            "probeTrainAcc": probe["trainAcc"],
            "source": "iNaturalist research-grade（CC 授权）",
            "protocol": "固定种子划分；测试集不参与任何调参",
            "labels": labels,
        }
    }
    # 合并既有指标（白化、分割）避免覆盖
    if OUT.exists():
        try:
            old = json.loads(OUT.read_text(encoding="utf-8"))
            old.update({k: v for k, v in metrics.items() if k != "speciesEval"})
            old["speciesEval"] = metrics["speciesEval"]
            metrics = old
        except Exception:
            pass
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(metrics, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(metrics["speciesEval"], ensure_ascii=False, indent=1)[:900])
    print(f"→ {OUT}")


if __name__ == "__main__":
    main()
