#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""白化分级信号验证：在少量样本上检验 双模型 + BioCLIP 提示词 + 颜色统计 的区分能力。"""
from __future__ import annotations

import json
import os
import random
import sys
from pathlib import Path

import numpy as np
import torch
from PIL import Image, ImageDraw, ImageFont

REPO = Path("D:/blue-coral-guardian")
CODE = REPO / "CODE"
sys.path.insert(0, str(CODE / "scripts"))
os.environ["CORAL_BLEACH_TRAINED_DIR"] = str(REPO / "MODELS" / "noaa-bleach-trained")
os.environ["CORAL_OPEN_TTA"] = "0"

import open_models as OM  # noqa: E402

SEVERITY_PROMPTS = [
    "a healthy colorful coral colony with normal color",
    "a slightly pale coral showing early bleaching",
    "a partially bleached coral with white patches",
    "a mostly bleached coral that is largely white",
    "a fully bleached coral, entirely white skeleton",
    "a dead coral colony covered by algae and rubble",
]


def color_stats(img: Image.Image) -> dict:
    a = np.asarray(img.convert("RGB")).astype(np.float32)
    mx, mn = a.max(axis=2), a.min(axis=2)
    chroma = mx - mn
    bright = a.mean(axis=2)
    whiteish = float(((chroma < 28) & (bright > 150)).mean())
    very_white = float(((chroma < 20) & (bright > 195)).mean())
    green_dominant = float(((a[:, :, 1] > a[:, :, 0] + 12) & (a[:, :, 1] > a[:, :, 2] + 12)).mean())
    return {
        "whiteish": round(whiteish, 4),
        "very_white": round(very_white, 4),
        "green_dominant": round(green_dominant, 4),
        "mean_chroma": round(float(chroma.mean()), 2),
        "mean_brightness": round(float(bright.mean()), 2),
    }


def main():
    random.seed(2026)
    noaa = REPO / "DATA" / "noaa_bleaching" / "train"
    items = []
    for cls in ("CORAL", "CORAL_BL"):
        ps = sorted((noaa / cls).glob("*.PNG"))[:60]
        items += [(p, f"noaa_{cls}") for p in ps]
    tp = REPO / "CODE" / "data" / "thirdparty_bleach"
    for cls in ("bleached", "healthy"):
        ps = sorted((tp / cls).glob("*.jpg"))
        items += [(p, f"tp_{cls}") for p in random.sample(ps, min(20, len(ps)))]
    print(f"[pilot] items={len(items)}", flush=True)

    primary, alt = OM.load_open_bleach(tta=False)
    device = next(primary["model"].base.parameters()).device
    print(f"[pilot] device={device}", flush=True)

    # BioCLIP 原生模型，仅复用已下载的权重
    sp = OM.load_open_species()
    clip = sp["model"].model
    tok = sp["model"].tokenizer
    with torch.no_grad():
        tf = tok(SEVERITY_PROMPTS).to(device)
        text_feat = clip.encode_text(tf)
        text_feat = text_feat / text_feat.norm(dim=-1, keepdim=True)

    out = []
    for i, (p, src) in enumerate(items):
        try:
            img = Image.open(p).convert("RGB")
        except Exception as e:
            out.append({"path": str(p), "src": src, "error": str(e)})
            continue
        x = primary["tf"](img).unsqueeze(0).to(device)
        with torch.no_grad():
            lp = torch.softmax(primary["model"](x), dim=1)[0].tolist()
            la = torch.softmax(alt["model"](x), dim=1)[0].tolist()
        cx = sp["tf"](img).unsqueeze(0).to(device)
        with torch.no_grad():
            feat = clip.encode_image(cx)
            feat = feat / feat.norm(dim=-1, keepdim=True)
            sim = (feat @ text_feat.T)[0].tolist()
        out.append({
            "path": str(p), "name": p.name, "src": src,
            "p_primary": [round(v, 4) for v in lp],
            "p_alt": [round(v, 4) for v in la],
            "clip_sim": [round(v, 4) for v in sim],
            "color": color_stats(img),
        })
        if (i + 1) % 20 == 0:
            print(f"[pilot] {i+1}/{len(items)}", flush=True)

    # 汇总
    for src in sorted({o["src"] for o in out if "src" in o}):
        rows = [o for o in out if o.get("src") == src]
        print(f"\n=== {src} n={len(rows)} ===")
        for k, idx in (("p_primary_bleached", 1), ("p_alt_bleached", 1), ("p_alt_dead", 2)):
            vals = [r["p_primary"][idx] if k.startswith("p_primary") else r["p_alt"][idx] for r in rows]
            print(f"  {k}: mean={np.mean(vals):.3f} median={np.median(vals):.3f} p10={np.percentile(vals,10):.3f} p90={np.percentile(vals,90):.3f}")
        for j, prompt in enumerate(SEVERITY_PROMPTS):
            vals = [r["clip_sim"][j] for r in rows]
            print(f"  clip[{j}]: {np.mean(vals):.3f}")
        for k in ("whiteish", "very_white", "mean_chroma"):
            vals = [r["color"][k] for r in rows]
            print(f"  color.{k}: mean={np.mean(vals):.3f} median={np.median(vals):.3f}")

    # 联系表：每组前 12 张，标注文件名 + 主模型白化概率 + CLIP 最高提示
    W, H, COLS = 240, 210, 5
    groups = {}
    for o in out:
        if "src" not in o:
            continue
        groups.setdefault(o["src"], []).append(o)
    sheets = []
    for src, rows in groups.items():
        rows = rows[:12]
        sheet = Image.new("RGB", (COLS * W, ((len(rows) + COLS - 1) // COLS) * H), "white")
        d = ImageDraw.Draw(sheet)
        for i, r in enumerate(rows):
            im = Image.open(r["path"]).convert("RGB")
            im.thumbnail((W - 8, H - 42))
            x, y = (i % COLS) * W, (i // COLS) * H
            sheet.paste(im, (x + 4, y + 4))
            top = max(range(6), key=lambda j: r["clip_sim"][j])
            label = f"{r['name'][:18]}\nP={r['p_primary'][1]:.2f} C{top}={r['clip_sim'][top]:.2f}"
            d.multiline_text((x + 4, y + H - 38), label, fill="black", spacing=2)
        out_path = REPO / "DATA" / f"_pilot_{src}.jpg"
        sheet.save(out_path, quality=88)
        sheets.append(str(out_path))

    result = {"prompts": SEVERITY_PROMPTS, "rows": out, "sheets": sheets}
    dest = REPO / "DATA" / "_bleach_pilot_signals.json"
    dest.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"\n[pilot] saved {dest}")
    print("[pilot] sheets:", *sheets, sep="\n  ")


if __name__ == "__main__":
    main()
