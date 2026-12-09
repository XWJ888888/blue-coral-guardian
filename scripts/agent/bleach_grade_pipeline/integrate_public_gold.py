#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""整合公开论文三分类数据集作为白化库的金标准锚点。

来源：esahit/coral-health-classification（CC BY 4.0）
  healthy 661 (BU124 + BHD537)
  unhealthy/bleached 508 (BU134 + BHD374)
  dead 430 (BHD150 + EILAT280)

用法：
  1) 拷贝到 DATA/bleach_grade_v1/gold_public/{label}/
  2) 用主模型打分，交叉验证：dead 类白化概率应显著低于 bleached 类
  3) 写 gold_manifest.jsonl，与现有弱标签库隔离
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import time
from collections import Counter
from pathlib import Path

import numpy as np
import torch
from PIL import Image

REPO = Path("D:/blue-coral-guardian")
CODE = REPO / "CODE"
sys.path.insert(0, str(CODE / "scripts"))
os.environ["CORAL_BLEACH_TRAINED_DIR"] = str(REPO / "MODELS" / "noaa-bleach-trained")
os.environ["CORAL_OPEN_TTA"] = "0"
import open_models as OM  # noqa: E402
from score_all import stats  # noqa: E402

SRC = REPO / "DATA/coral_health_public/total_dataset"
GOLD = REPO / "DATA/bleach_grade_v1/gold_public"
LABELS = {"healthy": "healthy", "unhealthy": "full", "dead": "dead"}


def main():
    for d in LABELS.values():
        (GOLD / d).mkdir(parents=True, exist_ok=True)
    files = []
    for p in sorted(SRC.iterdir()):
        if p.suffix.lower() not in (".jpg", ".png", ".jpeg"):
            continue
        lab = p.name.lower().split("_")[0]
        if lab not in LABELS:
            continue
        files.append((p, LABELS[lab], lab))

    primary, alt = OM.load_open_bleach(tta=False)
    dev = next(primary["model"].base.parameters()).device
    rows = []
    B = 64
    for s in range(0, len(files), B):
        chunk = files[s:s+B]
        imgs, ok = [], []
        for p, grade, raw in chunk:
            try:
                imgs.append(Image.open(p).convert("RGB")); ok.append((p, grade, raw))
            except Exception:
                pass
        if not ok:
            continue
        xp = torch.stack([primary["tf"](im) for im in imgs]).to(dev)
        with torch.no_grad():
            pp = torch.softmax(primary["model"](xp), dim=1).cpu().numpy()
        for (p, grade, raw), a, im in zip(ok, pp, imgs):
            dst = GOLD / grade / f"pub_{p.name}"
            if not dst.exists():
                shutil.copy2(p, dst)
            rows.append({
                "grade": grade, "raw_label": raw, "name": p.name,
                "p_bleach": round(float(a[1]), 4),
                "file": str(dst), "license": "CC BY 4.0",
                "source": "esahit/coral-health-classification (Jamil 2021 + EILAT)",
                **stats(im),
            })
        print(f"[gold] {min(s+B,len(files))}/{len(files)}", flush=True)

    (GOLD / "manifest.jsonl").write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in rows), encoding="utf-8")

    # 交叉验证：三类白化概率分布应该 healthy < dead < bleached
    by = {}
    for lab in LABELS.values():
        vals = [r["p_bleach"] for r in rows if r["grade"] == lab]
        by[lab] = {"n": len(vals), "mean": round(float(np.mean(vals)), 3),
                   "median": round(float(np.median(vals)), 3)}
    print("[gold] p_bleach by label:", json.dumps(by, ensure_ascii=False), flush=True)

    report = {
        "source": "esahit/coral-health-classification",
        "license": "CC BY 4.0",
        "total": len(rows),
        "by_grade": dict(Counter(r["grade"] for r in rows)),
        "cross_check": by,
        "note": ("公开论文标注作为金标准锚点；交叉验证用NOAA白化模型，"
                 "若 dead 类 p_bleach 显著低于 bleached 类，说明标注口径与现有模型一致，可用于分级训练。"),
    }
    (GOLD / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2), flush=True)


if __name__ == "__main__":
    main()
