#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""新抓白化批次最终质量闸门（保守口径）。

1) 来源为白化关键词检索，判为 healthy 的图片不符合入库意图 → 全部隔离；
2) BioCLIP 属级 top-prob < 0.25（约 5% 最低分）→ 判疑似非珊瑚 → 隔离；
3) 其余保留，但统一标记 needs_review=True，不视为已人工确认的金标准。
"""
from __future__ import annotations

import json
import shutil
from pathlib import Path

REPO = Path("D:/blue-coral-guardian")
CLEAN = REPO / "DATA" / "bleach_grade_v1"
MANIFEST = CLEAN / "manifest.jsonl"
REPORT = CLEAN / "report.json"
GATE = CLEAN / "incoming" / "gate_scores.jsonl"
TH = 0.25

sims = {json.loads(l)["path"]: json.loads(l)["top_prob"]
        for l in GATE.read_text(encoding="utf-8").splitlines()}
man = [json.loads(l) for l in MANIFEST.read_text(encoding="utf-8").splitlines()]

moved = {"intent": 0, "gate": 0}
kept = 0
for m in man:
    if m.get("source") != "bleach_crawl" or m.get("action") != "keep":
        continue
    reason = None
    if m.get("grade") == "healthy":
        reason = "search_intent_mismatch_healthy"
    elif sims.get(m["origin_path"], 1.0) < TH:
        reason = "non_coral_gate_low_bioclip"
    if reason:
        src = Path(m["clean_path"])
        dst = CLEAN / "quarantine" / f"gated__{src.name}"
        if src.exists() and not dst.exists():
            shutil.move(str(src), str(dst))
        m["action"] = "quarantine"
        m["reason"] = reason
        m["grade"] = ""
        m["clean_path"] = str(dst)
        m["bioclip_top"] = sims.get(m["origin_path"])
        moved["intent" if "intent" in reason else "gate"] += 1
    else:
        m["needs_review"] = True
        m["bioclip_top"] = sims.get(m["origin_path"])
        kept += 1

MANIFEST.write_text("\n".join(json.dumps(x, ensure_ascii=False) for x in man), encoding="utf-8")
rep = json.loads(REPORT.read_text(encoding="utf-8"))
rep["crawl_gate"] = {
    "threshold": TH,
    "moved_intent": moved["intent"],
    "moved_low_bioclip": moved["gate"],
    "kept_provisional": kept,
    "note": ("新抓批次仅作候选：健康类因检索意图不符隔离；"
             "BioCLIP 属级低分疑似非珊瑚隔离；其余保留但标记 needs_review，"
             "不纳入金标准训练集，待人工抽样确认后再转正。"),
}
REPORT.write_text(json.dumps(rep, ensure_ascii=False, indent=2), encoding="utf-8")
print(json.dumps(rep["crawl_gate"], ensure_ascii=False, indent=2))
