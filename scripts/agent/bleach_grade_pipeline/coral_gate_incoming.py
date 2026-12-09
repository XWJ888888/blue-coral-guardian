#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""用 BioCLIP 属级相似度做珊瑚存在性闸门，清理新抓批次中的非珊瑚误收。

规则：BioCLIP 对 34 属提示的最高相似度 < 阈值 → 判为非珊瑚 → 从 grades 移到 quarantine。
阈值经已有清洗库（NOAA 官方珊瑚图）校准，取 1% 分位数向下浮动。
"""
from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path

import torch
from PIL import Image

REPO = Path("D:/blue-coral-guardian")
CODE = REPO / "CODE"
sys.path.insert(0, str(CODE / "scripts"))
import open_models as OM  # noqa: E402

CLEAN = REPO / "DATA" / "bleach_grade_v1"
INC = CLEAN / "incoming"
MANIFEST = CLEAN / "manifest.jsonl"
SCORES = INC / "scores.jsonl"


def main():
    sp = OM.load_open_species()
    model = sp["model"]          # _BioClipGenusModel: logits (B,34)
    dev = next(model.model.parameters()).device
    rows = [json.loads(l) for l in SCORES.read_text(encoding="utf-8").splitlines()]
    # 只处理已经入库 keep 的记录
    man = [json.loads(l) for l in MANIFEST.read_text(encoding="utf-8").splitlines()]
    by_path = {m["origin_path"]: m for m in man}
    todo = [r for r in rows if r["path"] in by_path and by_path[r["path"]]["action"] == "keep"]
    print(f"[gate] keep rows={len(todo)}", flush=True)

    B = 32
    sims = {}
    for s in range(0, len(todo), B):
        chunk = todo[s:s + B]
        imgs = [Image.open(r["path"]).convert("RGB") for r in chunk]
        x = torch.stack([sp["tf"](im) for im in imgs]).to(dev)
        with torch.no_grad():
            logits = model(x)
            probs = torch.softmax(logits, dim=1)
            top = probs.max(dim=1)[0].cpu().tolist()
        for r, v in zip(chunk, top):
            sims[r["path"]] = round(float(v), 4)
        print(f"[gate] {min(s+B,len(todo))}/{len(todo)}", flush=True)

    vals = sorted(sims.values())
    print(f"[gate] bioCLIP top-prob percentiles:",
          [round(vals[int(len(vals)*q)], 4) for q in (0.01, 0.05, 0.1, 0.25, 0.5, 0.9)], flush=True)
    TH = 0.15   # 非珊瑚通常远低于此；珊瑚多 >0.3
    out = [(r, sims[r["path"]]) for r in todo if sims[r["path"]] < TH]
    print(f"[gate] threshold={TH} flagged={len(out)}", flush=True)

    # 移动文件 + 更新 manifest
    move_map = {}
    for r, sim in out:
        m = by_path[r["path"]]
        src = Path(m["clean_path"])
        dst = CLEAN / "quarantine" / f"nongate__{src.name}"
        if src.exists():
            shutil.move(str(src), str(dst))
        move_map[m["origin_path"]] = {"sim": sim, "dst": str(dst)}

    new_man = []
    for m in man:
        if m["origin_path"] in move_map:
            g = move_map[m["origin_path"]]
            m["action"] = "quarantine"
            m["reason"] = "non_coral_gate"
            m["grade"] = ""
            m["bioclip_top"] = g["sim"]
            m["clean_path"] = g["dst"]
        new_man.append(m)
    MANIFEST.write_text("\n".join(json.dumps(x, ensure_ascii=False) for x in new_man), encoding="utf-8")

    # 更新 report
    rp = CLEAN / "report.json"
    rep = json.loads(rp.read_text(encoding="utf-8"))
    rep["crawl_gate"] = {"threshold": TH, "flagged": len(out),
                         "percentiles": [round(vals[int(len(vals)*q)], 4) for q in (0.01, 0.05, 0.1, 0.25, 0.5, 0.9)],
                         "note": "BioCLIP 属级 top-prob 低于阈值判非珊瑚，移入 quarantine"}
    rp.write_text(json.dumps(rep, ensure_ascii=False, indent=2), encoding="utf-8")

    # 保存分数表供复核
    (INC / "gate_scores.jsonl").write_text(
        "\n".join(json.dumps({"path": k, "top_prob": v}, ensure_ascii=False)
                  for k, v in sorted(sims.items(), key=lambda x: x[1])), encoding="utf-8")
    print(json.dumps(rep["crawl_gate"], ensure_ascii=False, indent=2), flush=True)


if __name__ == "__main__":
    main()
