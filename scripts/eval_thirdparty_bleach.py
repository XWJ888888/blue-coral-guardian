#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""第三方零重叠白化测试集评测
================================================================
用 fetch_thirdparty_bleach.py 抓来的 iNat 数据（与 NOAA ESD 零重叠）
实测主模型（noaa-bleach-trained）与共识机制的真实二分类表现。

输出 reports/thirdparty_bleach_eval.json + 控制台摘要。
"""
import json
import os
import sys
from pathlib import Path

import torch
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))
# 与生产一致：NOAA 微调 ViT 为主判据，BEiT 3 类为共识副模型
os.environ.setdefault("CORAL_BLEACH_TRAINED_DIR", str(ROOT.parent / "MODELS" / "noaa-bleach-trained"))
import open_models as OM  # noqa: E402

DATA = ROOT / "data" / "thirdparty_bleach"
OUT = ROOT / "reports" / "thirdparty_bleach_eval.json"


def collect():
    items = []
    for dname, label in (("healthy", "healthy"), ("bleached", "bleached")):
        d = DATA / dname
        if not d.exists():
            continue
        for p in sorted(d.glob("*.jpg")):
            items.append((p, label))
    return items


def _dev(bundle):
    m = bundle["model"]
    base = getattr(m, "base", m)
    return next(base.parameters()).device


def predict(bundle, img):
    x = bundle["tf"](img.convert("RGB")).unsqueeze(0).to(_dev(bundle))
    with torch.no_grad():
        logits = bundle["model"](x)
    probs = torch.softmax(logits / bundle.get("temp", 1.0), dim=1)[0].tolist()
    classes = bundle["classes"]
    idx = max(range(len(probs)), key=lambda i: probs[i])
    return classes[idx], probs[idx]


def main():
    items = collect()
    if not items:
        raise SystemExit("没有测试图片，先运行 fetch_thirdparty_bleach.py")
    mp, ma = OM.load_open_bleach()
    print(f"样本 {len(items)} 张 | 主模型 {mp['name']} | 共识 {'开' if ma else '关'}")

    n = tp = fp = tn = fn = 0
    cons_split = cons_total = cons_consistent = 0
    per_class = {"healthy": [0, 0], "bleached": [0, 0]}  # [correct, total]
    for p, gold in items:
        try:
            img = Image.open(p)
        except Exception:
            continue
        pred, conf = predict(mp, img)
        if pred not in ("healthy", "bleached"):
            # 三态模型输出 dead → 按最近二类（取 healthy/bleached 概率大者）折算
            dev = _dev(mp)
            x = mp["tf"](img.convert("RGB")).unsqueeze(0).to(dev)
            with torch.no_grad():
                probs = torch.softmax(mp["model"](x) / mp.get("temp", 1.0), dim=1)[0].tolist()
            c = mp["classes"]
            pred = max(("healthy", "bleached"), key=lambda k: probs[c.index(k)] if k in c else -1)
        ok = int(pred == gold)
        per_class[gold][0] += ok
        per_class[gold][1] += 1
        tp += ok if gold == "bleached" else 0
        fp += 1 if (gold == "healthy" and pred == "bleached") else 0
        tn += ok if gold == "healthy" else 0
        fn += 1 if (gold == "bleached" and pred == "healthy") else 0
        n += 1
        if ma is not None:
            p2, _ = predict(ma, img)
            cons_total += 1
            cons_consistent += int(p2 == pred)

    acc = (tp + tn) / max(n, 1)
    prec = tp / max(tp + fp, 1)
    rec = tp / max(tp + fn, 1)
    f1 = 2 * prec * rec / max(prec + rec, 1e-9)
    rep = {
        "dataset": "iNaturalist third-party (zero overlap with NOAA ESD)",
        "n": n,
        "per_class": {k: {"n": v[1], "acc": round(v[0] / max(v[1], 1), 4)} for k, v in per_class.items()},
        "accuracy": round(acc, 4),
        "precision": round(prec, 4),
        "recall": round(rec, 4),
        "f1": round(f1, 4),
        "dual_model_consistency": (round(cons_consistent / cons_total, 4) if cons_total else None),
        "caveat": "标签来自 iNat 观测文本检索，可能含少量噪声；与训练集来源完全不同故为零重叠",
    }
    OUT.write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(rep, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
