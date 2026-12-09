#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""对全部现有白化图库做统一打分（不改动原文件）。

输出：DATA/_bleach_grade_work/scores.jsonl
字段：path, rel, source, split, official, p_bleach, p_alt_h, p_alt_b, p_alt_d,
      whiteish, very_white, chroma, blur, size
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

import cv2
import numpy as np
import torch
from PIL import Image

REPO = Path("D:/blue-coral-guardian")
CODE = REPO / "CODE"
sys.path.insert(0, str(CODE / "scripts"))
os.environ["CORAL_BLEACH_TRAINED_DIR"] = str(REPO / "MODELS" / "noaa-bleach-trained")
os.environ["CORAL_OPEN_TTA"] = "0"

import open_models as OM  # noqa: E402

WORK = REPO / "DATA" / "_bleach_grade_work"
WORK.mkdir(parents=True, exist_ok=True)


def collect():
    items = []
    noaa = REPO / "DATA" / "noaa_bleaching"
    for split in ("train", "val", "test"):
        for cls in ("CORAL", "CORAL_BL"):
            for p in sorted((noaa / split / cls).glob("*.PNG")):
                items.append({"path": p, "source": "noaa", "split": split, "official": cls})
    tp = REPO / "CODE" / "data" / "thirdparty_bleach"
    for cls in ("healthy", "bleached"):
        for p in sorted((tp / cls).glob("*.jpg")):
            items.append({"path": p, "source": "thirdparty", "split": cls, "official": cls})
    ip = REPO / "CODE" / "data" / "processed" / "bleaching_ip"
    for p in sorted(ip.glob("*")):
        if p.suffix.lower() in (".jpg", ".jpeg", ".png"):
            items.append({"path": p, "source": "bleaching_ip", "split": "pseudo", "official": ""})
    return items


def stats(img: Image.Image):
    a = np.asarray(img.convert("RGB"))
    gray = cv2.cvtColor(a, cv2.COLOR_RGB2GRAY)
    blur = float(cv2.Laplacian(gray, cv2.CV_64F).var())
    f = a.astype(np.float32)
    mx, mn = f.max(axis=2), f.min(axis=2)
    chroma = mx - mn
    bright = f.mean(axis=2)
    whiteish = float(((chroma < 28) & (bright > 150)).mean())
    very_white = float(((chroma < 20) & (bright > 195)).mean())
    green = float(((f[:, :, 1] > f[:, :, 0] + 12) & (f[:, :, 1] > f[:, :, 2] + 12)).mean())
    return {
        "whiteish": round(whiteish, 4),
        "very_white": round(very_white, 4),
        "green": round(green, 4),
        "chroma": round(float(chroma.mean()), 2),
        "blur": round(blur, 2),
        "size": list(img.size),
    }


def main():
    items = collect()
    print(f"[score] total={len(items)}", flush=True)
    primary, alt = OM.load_open_bleach(tta=False)
    dev = next(primary["model"].base.parameters()).device
    tf_p, tf_a = primary["tf"], alt["tf"]
    mp, ma = primary["model"], alt["model"]

    B = 64
    out_path = WORK / "scores.jsonl"
    t0 = time.time()
    with out_path.open("w", encoding="utf-8") as fh:
        for s in range(0, len(items), B):
            batch = items[s:s + B]
            imgs, valid = [], []
            for it in batch:
                try:
                    im = Image.open(it["path"]).convert("RGB")
                    st = stats(im)
                    imgs.append(im)
                    valid.append((it, st))
                except Exception as e:
                    fh.write(json.dumps({
                        "path": str(it["path"]), "source": it["source"],
                        "split": it["split"], "official": it["official"],
                        "error": str(e),
                    }, ensure_ascii=False) + "\n")
            if not valid:
                continue
            xp = torch.stack([tf_p(im) for im in imgs]).to(dev)
            xa = torch.stack([tf_a(im) for im in imgs]).to(dev)
            with torch.no_grad():
                pp = torch.softmax(mp(xp), dim=1).cpu().numpy()
                pa = torch.softmax(ma(xa), dim=1).cpu().numpy()
            for (it, st), a, b in zip(valid, pp, pa):
                fh.write(json.dumps({
                    "path": str(it["path"]), "source": it["source"],
                    "split": it["split"], "official": it["official"],
                    "p_bleach": round(float(a[1]), 4),
                    "p_alt_h": round(float(b[0]), 4),  # CANON: healthy, bleached, dead
                    "p_alt_b": round(float(b[1]), 4),
                    "p_alt_d": round(float(b[2]), 4),
                    **st,
                }, ensure_ascii=False) + "\n")
            if (s + B) % 640 == 0:
                el = time.time() - t0
                print(f"[score] {min(s+B,len(items))}/{len(items)} elapsed={el:.0f}s", flush=True)

    print(f"[score] done {time.time()-t0:.0f}s -> {out_path}", flush=True)

    # 快速分布统计
    rows = [json.loads(l) for l in out_path.read_text(encoding="utf-8").splitlines()]
    for src in ("noaa", "thirdparty", "bleaching_ip"):
        for lab in sorted({r.get("official", "") for r in rows if r.get("source") == src}):
            sel = [r for r in rows if r.get("source") == src and r.get("official") == lab and "p_bleach" in r]
            if not sel:
                continue
            pb = np.array([r["p_bleach"] for r in sel])
            wh = np.array([r["whiteish"] for r in sel])
            print(f"[dist] {src}/{lab}: n={len(sel)} pb<0.2={int((pb<0.2).sum())} "
                  f"0.2-0.8={int(((pb>=0.2)&(pb<=0.8)).sum())} pb>0.8={int((pb>0.8).sum())} "
                  f"white>0.15={int((wh>0.15).sum())} blur<30={int((np.array([r['blur'] for r in sel])<30).sum())}")


if __name__ == "__main__":
    main()
