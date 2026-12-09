#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""补分 bleaching_ip 嵌套目录的 30 张伪标签图片，追加到 scores.jsonl。"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import torch
from PIL import Image

REPO = Path("D:/blue-coral-guardian")
CODE = REPO / "CODE"
sys.path.insert(0, str(CODE / "scripts"))
os.environ["CORAL_BLEACH_TRAINED_DIR"] = str(REPO / "MODELS" / "noaa-bleach-trained")
os.environ["CORAL_OPEN_TTA"] = "0"
import open_models as OM  # noqa: E402
from score_all import stats  # noqa: E402

WORK = REPO / "DATA" / "_bleach_grade_work"
OUT = WORK / "scores.jsonl"
existing = {json.loads(l)["path"] for l in OUT.read_text(encoding="utf-8").splitlines()}
files = sorted((REPO / "CODE/data/processed/bleaching_ip").rglob("*.jpg"))
todo = [p for p in files if str(p) not in existing]
print(f"[ip] todo={len(todo)}")

primary, alt = OM.load_open_bleach(tta=False)
dev = next(primary["model"].base.parameters()).device
rows = []
for p in todo:
    img = Image.open(p).convert("RGB")
    xp = primary["tf"](img).unsqueeze(0).to(dev)
    xa = alt["tf"](img).unsqueeze(0).to(dev)
    with torch.no_grad():
        a = torch.softmax(primary["model"](xp), dim=1)[0].cpu().tolist()
        b = torch.softmax(alt["model"](xa), dim=1)[0].cpu().tolist()
    rows.append({
        "path": str(p), "source": "bleaching_ip",
        "split": p.parent.name, "official": p.parent.name,
        "p_bleach": round(a[1], 4), "p_alt_h": round(b[0], 4),
        "p_alt_b": round(b[1], 4), "p_alt_d": round(b[2], 4),
        **stats(img),
    })
with OUT.open("a", encoding="utf-8") as f:
    for r in rows:
        f.write(json.dumps(r, ensure_ascii=False) + "\n")
print(f"[ip] appended {len(rows)}")
