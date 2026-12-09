#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""为存疑样本生成带编号的联系表，供人工视觉复核。"""
from __future__ import annotations

import json
from pathlib import Path

from PIL import Image, ImageDraw

REPO = Path("D:/blue-coral-guardian")
WORK = REPO / "DATA" / "_bleach_grade_work"
OUT = WORK / "review"
OUT.mkdir(parents=True, exist_ok=True)
rows = [json.loads(l) for l in (WORK / "scores.jsonl").read_text(encoding="utf-8").splitlines()]


def groups():
    h = [r for r in rows if r.get("source") == "noaa" and r.get("official") == "CORAL" and "p_bleach" in r]
    b = [r for r in rows if r.get("source") == "noaa" and r.get("official") == "CORAL_BL" and "p_bleach" in r]
    tp = [r for r in rows if r.get("source") == "thirdparty" and "p_bleach" in r]
    ip = [r for r in rows if r.get("source") == "bleaching_ip" and "p_bleach" in r]
    return {
        "A_healthy_suspect": [r for r in h if r["p_bleach"] >= 0.4],
        "B_bleached_suspect": [r for r in b if r["p_bleach"] < 0.5],
        "C_bleached_lowwhite": [r for r in b if r["p_bleach"] >= 0.5 and r["whiteish"] < 0.02],
        "D_thirdparty": tp,
        "E_ip": ip,
    }


def sheet(name, subset, per=36, cols=6):
    cw, ch = 200, 172
    paths = []
    for k in range(0, len(subset), per):
        part = subset[k:k + per]
        im = Image.new("RGB", (cw * cols, ch * ((len(part) + cols - 1) // cols)), "white")
        d = ImageDraw.Draw(im)
        for i, r in enumerate(part):
            x, y = (i % cols) * cw, (i // cols) * ch
            try:
                src = Image.open(r["path"]).convert("RGB")
                src.thumbnail((cw - 8, 128))
                im.paste(src, (x + 4, y + 4))
            except Exception:
                pass
            tag = f"#{k+i:04d} {r.get('official','?')[:4]} P={r['p_bleach']:.2f} W={r['whiteish']:.2f}"
            d.text((x + 4, y + 134), tag, fill="black")
            d.text((x + 4, y + 150), Path(r["path"]).name[:20], fill="gray")
        p = OUT / f"{name}_{k//per:02d}.jpg"
        im.save(p, quality=88)
        paths.append(str(p))
    return paths


def main():
    g = groups()
    manifest = {}
    for name, subset in g.items():
        manifest[name] = [r["path"] for r in subset]
        sheet_paths = sheet(name, subset)
        print(name, len(subset), "->", len(sheet_paths), "sheets")
    (OUT / "index.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")
    # 全局编号表：复核时按 #编号 回查
    allrows = []
    for name, subset in g.items():
        for i, r in enumerate(subset):
            allrows.append({"review_id": f"{name}:{i:04d}", **r})
    (OUT / "review_rows.jsonl").write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in allrows), encoding="utf-8")
    print("total review rows", len(allrows))


if __name__ == "__main__":
    main()
