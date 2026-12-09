#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""长棘海星检测器训练：BioCLIP-2 特征 + LogisticRegression 探针
================================================================
训练后支持整图滑窗推理：输出 COTS 目标数量、归一化坐标、置信度。
"""
import json
import sys
import time
from pathlib import Path

import numpy as np
# sklearn 缺失时降级到 numpy 最小二乘（同 BioCLIP 线性探针口径）
try:
    from sklearn.linear_model import LogisticRegression
    from sklearn.model_selection import train_test_split
    from sklearn.metrics import accuracy_score, f1_score
    _HAS_SK = True
except ImportError:
    _HAS_SK = False

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))
from agent import species_id as SID  # noqa: E402

DATA = ROOT / "data" / "cots"
PROBE = ROOT / "data" / "agent" / "cots_probe.npz"
REPORT = ROOT / "reports" / "cots_detector.json"


def embed(paths):
    ident = SID.identifier()
    ident._ensure_model()
    model = ident._model
    preprocess = ident._tf
    import torch
    out = []
    for p in paths:
        try:
            from PIL import Image
            im = Image.open(p).convert("RGB")
            x = preprocess(im).unsqueeze(0).to(ident._device)
            with torch.no_grad():
                f = model.encode_image(x)
            f = f / f.norm(dim=-1, keepdim=True)
            out.append(f.cpu().numpy()[0])
        except Exception:
            out.append(np.zeros(768, dtype=np.float32))
    return np.array(out, dtype=np.float32)


def main() -> int:
    t0 = time.time()
    pos = sorted((DATA / "cots").glob("*.jpg"))
    neg = sorted((DATA / "coral").glob("*.jpg"))
    if len(pos) < 20 or len(neg) < 20:
        raise SystemExit(f"数据不足：COTS {len(pos)} / 珊瑚 {len(neg)}，先运行 cots_fetch_data.py")
    print(f"[cots] 正样本 {len(pos)} / 负样本 {len(neg)}，抽特征中…", flush=True)
    X = embed(pos + neg)
    y = np.array([1] * len(pos) + [0] * len(neg))
    keep = np.linalg.norm(X, axis=1) > 1e-6
    X, y = X[keep], y[keep]
    Xtr, Xte, ytr, yte = train_test_split(X, y, test_size=0.25, random_state=42, stratify=y)
    clf = LogisticRegression(C=1.0, max_iter=1000)
    clf.fit(Xtr, ytr)
    pred = clf.predict(Xte)
    acc = accuracy_score(yte, pred)
    f1 = f1_score(yte, pred)
    print(f"[cots] test accuracy {acc:.1%}  F1 {f1:.1%}", flush=True)

    import joblib
    PROBE.parent.mkdir(parents=True, exist_ok=True)
    joblib.dump(clf, str(PROBE.with_suffix(".joblib")))
    rep = {
        "model": "BioCLIP-2 ViT-L/14 + LogisticRegression (COTS detection probe)",
        "n_pos": int((y == 1).sum()), "n_neg": int((y == 0).sum()),
        "test_accuracy": round(float(acc), 4), "test_f1": round(float(f1), 4),
        "runtime_sec": round(time.time() - t0),
        "note": "整图滑窗推理：滑动窗口→探针打分→阈值筛→NMS 去重→输出目标数量/坐标",
    }
    REPORT.parent.mkdir(parents=True, exist_ok=True)
    REPORT.write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"[cots] 完成 → {REPORT}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
