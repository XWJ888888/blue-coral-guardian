#!/usr/bin/env python
"""在 NOAA 官方测试集上评测白化模型（现有权重 vs 微调权重）。

用法：
    python eval_noaa_test.py                          # 评测现有 NOAA 官方权重
    CORAL_BLEACH_TRAINED_DIR=... python eval_noaa_test.py --trained  # 评测微调权重
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REPO = ROOT.parent
sys.path.insert(0, str(ROOT / "scripts"))

TEST_DIR = REPO / "DATA" / "noaa_bleaching" / "test"
CLASSES = ["CORAL", "CORAL_BL"]
LABEL2ID = {"CORAL": 0, "CORAL_BL": 1}


def collect(limit=None):
    items = []
    for cls in CLASSES:
        d = TEST_DIR / cls
        if not d.exists():
            print(f"  ⚠️ 缺少 {d}")
            continue
        # Windows 文件系统大小写不敏感，*.PNG 与 *.png 会重复匹配同一文件 → 去重
        fs = sorted(set(list(d.glob("*.PNG")) + list(d.glob("*.png"))))
        if limit:
            fs = fs[:limit]
        items += [(p, LABEL2ID[cls]) for p in fs]
    return items


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--trained", action="store_true", help="评测微调权重（用 CORAL_BLEACH_TRAINED_DIR）")
    ap.add_argument("--limit", type=int, default=None, help="每类最多取N张（快速验证）")
    ap.add_argument("--batch-size", type=int, default=32)
    args = ap.parse_args()

    import torch
    from transformers import AutoImageProcessor, AutoModelForImageClassification
    from torch.utils.data import Dataset, DataLoader
    from PIL import Image

    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    print(f"[设备] {device}" + (f" — {torch.cuda.get_device_name(0)}" if device.type == "cuda" else ""))

    model_dir = os.environ.get("CORAL_BLEACH_TRAINED_DIR", "").strip() if args.trained else ""
    if not model_dir:
        # ROOT=CODE，模型在 CODE 的上级 MODELS/
        model_dir = str(ROOT.parent / "MODELS" / "noaa-bleach-vit")
    print(f"[模型] {model_dir}")
    proc = AutoImageProcessor.from_pretrained(model_dir)
    model = AutoModelForImageClassification.from_pretrained(model_dir).eval().to(device)

    items = collect(args.limit)
    print(f"[数据] test 集 {len(items)} 张")
    if not items:
        print("❌ 无测试数据")
        sys.exit(1)

    class DS(Dataset):
        def __init__(self, data):
            self.data = data
        def __len__(self):
            return len(self.data)
        def __getitem__(self, i):
            p, y = self.data[i]
            img = Image.open(p).convert("RGB")
            return proc(images=img, return_tensors="pt")["pixel_values"][0], y

    loader = DataLoader(DS(items), batch_size=args.batch_size, shuffle=False, num_workers=0)
    t0 = time.time()
    tp = tn = fp = fn = 0
    with torch.no_grad():
        for xb, yb in loader:
            xb = xb.to(device)
            with torch.autocast(device_type=device.type, enabled=(device.type == "cuda")):
                pred = model(pixel_values=xb).logits.argmax(-1).cpu()
            for t, p in zip(yb.tolist(), pred.tolist()):
                if t == 1 and p == 1: tp += 1
                elif t == 0 and p == 1: fp += 1
                elif t == 1 and p == 0: fn += 1
                else: tn += 1
    n = tp + tn + fp + fn
    acc = (tp + tn) / n if n else 0
    prec = tp / (tp + fp) if tp + fp else 0
    rec = tp / (tp + fn) if tp + fn else 0
    f1 = 2 * prec * rec / (prec + rec) if prec + rec else 0
    print("\n========== NOAA 官方测试集评测 ==========")
    print(f"  样本数   : {n}")
    print(f"  准确率   : {acc:.1%}")
    print(f"  白化精确率: {prec:.1%}")
    print(f"  白化召回率: {rec:.1%}")
    print(f"  F1       : {f1:.1%}")
    print(f"  混淆矩阵 : TP={tp} FP={fp} FN={fn} TN={tn}")
    print(f"  耗时     : {time.time()-t0:.1f}s")
    print("==========================================")
    out = {
        "model": model_dir, "trained": args.trained, "n": n,
        "accuracy": round(acc, 4), "precision": round(prec, 4),
        "recall": round(rec, 4), "f1": round(f1, 4),
        "tp": tp, "fp": fp, "fn": fn, "tn": tn,
        "elapsed_s": round(time.time() - t0, 1),
        "device": str(device),
    }
    p = ROOT / "data" / ("noaa_test_trained.json" if args.trained else "noaa_test_official.json")
    p.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"结果写入 {p}")


if __name__ == "__main__":
    main()
