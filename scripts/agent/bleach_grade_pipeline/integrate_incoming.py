#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""将新抓取的白化场景图片打分、分级并并入清洗库。"""
from __future__ import annotations

import json
import os
import shutil
import sys
import time
from collections import Counter
from pathlib import Path

import torch
from PIL import Image

REPO = Path("D:/blue-coral-guardian")
CODE = REPO / "CODE"
sys.path.insert(0, str(CODE / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
os.environ["CORAL_BLEACH_TRAINED_DIR"] = str(REPO / "MODELS" / "noaa-bleach-trained")
os.environ["CORAL_OPEN_TTA"] = "0"
import open_models as OM  # noqa: E402
from score_all import stats  # noqa: E402
from build_clean_grade import decide, grade_of, RULE_VERSION  # noqa: E402

CLEAN = REPO / "DATA" / "bleach_grade_v1"
INC = CLEAN / "incoming"
META = INC / "meta.jsonl"
MANIFEST = CLEAN / "manifest.jsonl"
REPORT = CLEAN / "report.json"


def main():
    if not META.exists():
        raise SystemExit("no incoming meta")
    metas = [json.loads(l) for l in META.read_text(encoding="utf-8").splitlines()]
    existing = {json.loads(l).get("origin_path") for l in MANIFEST.read_text(encoding="utf-8").splitlines()}
    todo = [m for m in metas if m["path"] not in existing]
    print(f"[integrate] incoming={len(metas)} todo={len(todo)}", flush=True)
    if not todo:
        return

    primary, alt = OM.load_open_bleach(tta=False)
    dev = next(primary["model"].base.parameters()).device
    score_rows = []
    B = 48
    for s in range(0, len(todo), B):
        chunk = todo[s:s + B]
        imgs, valid = [], []
        for m in chunk:
            try:
                im = Image.open(m["path"]).convert("RGB")
                imgs.append(im)
                valid.append(m)
            except Exception:
                pass
        if not valid:
            continue
        xp = torch.stack([primary["tf"](im) for im in imgs]).to(dev)
        xa = torch.stack([alt["tf"](im) for im in imgs]).to(dev)
        with torch.no_grad():
            pp = torch.softmax(primary["model"](xp), dim=1).cpu().numpy()
            pa = torch.softmax(alt["model"](xa), dim=1).cpu().numpy()
        for m, a, b, im in zip(valid, pp, pa, imgs):
            score_rows.append({
                "path": m["path"], "source": "bleach_crawl", "split": m.get("scene", "reef"),
                "official": "", "p_bleach": round(float(a[1]), 4),
                "p_alt_h": round(float(b[0]), 4), "p_alt_b": round(float(b[1]), 4),
                "p_alt_d": round(float(b[2]), 4), **stats(im), "meta": m,
            })
        print(f"[integrate] scored {min(s+B,len(todo))}/{len(todo)}", flush=True)

    (INC / "scores.jsonl").write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in score_rows), encoding="utf-8")

    actions = Counter()
    grades = Counter()
    records = []
    for r in score_rows:
        # 新抓数据采用与第三方集相同的“模型共识优先”规则
        probe = dict(r)
        probe["source"] = "thirdparty"
        action, reason = decide(probe)
        if action == "keep":
            grade, sev = grade_of(r, reason)
            dest = CLEAN / "grades" / grade / f"crawl__{r['split']}__{Path(r['path']).name}"
            grades[grade] += 1
        else:
            grade, sev = "", None
            dest = CLEAN / ("rejected" if action == "reject" else action) / f"crawl__{Path(r['path']).name}"
        actions[action] += 1
        if not dest.exists():
            shutil.copy2(r["path"], dest)
        m = r["meta"]
        records.append({
            "id": dest.stem, "source": "bleach_crawl", "split": r["split"],
            "official": "", "action": action, "reason": reason,
            "grade": grade, "severity": sev,
            "p_bleach": r["p_bleach"], "p_alt_h": r["p_alt_h"],
            "p_alt_b": r["p_alt_b"], "p_alt_d": r["p_alt_d"],
            "whiteish": r["whiteish"], "blur": r["blur"],
            "license": m.get("license", ""), "url": m.get("url", ""),
            "scene": m.get("scene", ""), "query": m.get("query", ""),
            "taxon": m.get("taxon", ""), "description": m.get("description", ""),
            "origin_path": r["path"], "clean_path": str(dest),
        })
    with MANIFEST.open("a", encoding="utf-8") as f:
        for rec in records:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")

    rep = json.loads(REPORT.read_text(encoding="utf-8"))
    rep["crawl_added"] = {
        "total": len(score_rows), "actions": dict(actions), "grades": dict(grades),
        "integrated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    for k, v in grades.items():
        rep["grade_counts"][k] = rep["grade_counts"].get(k, 0) + v
    REPORT.write_text(json.dumps(rep, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(rep["crawl_added"], ensure_ascii=False, indent=2), flush=True)


if __name__ == "__main__":
    main()
