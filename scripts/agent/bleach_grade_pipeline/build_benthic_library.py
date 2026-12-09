#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""构建珊瑚底栖生物库：在 fauna_corpus 142 类(每类16张)基础上合规补抓到 60+ 张。

输出：DATA/benthic_library/
  images/{species}/  图片
  manifest.jsonl
  report.json
"""
from __future__ import annotations

import io
import json
import shutil
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import requests
from PIL import Image

REPO = Path("D:/blue-coral-guardian")
SRC = REPO / "CODE/data/fauna_corpus"
OUT = REPO / "DATA/benthic_library"
IMG = OUT / "images"
IMG.mkdir(parents=True, exist_ok=True)
MANIFEST = OUT / "manifest.jsonl"
UA = {"User-Agent": "blue-coral-guardian/1.0 (research; CC-licensed benthic corpus)"}
INAT = "https://api.inaturalist.org/v1/observations"
TARGET = 60


def get_json(url, params, tries=3, timeout=40):
    for i in range(tries):
        try:
            r = requests.get(url, params=params, headers=UA, timeout=timeout)
            r.raise_for_status()
            return r.json()
        except Exception:
            if i == tries - 1:
                return {}
            time.sleep(1.5 * (i + 1))
    return {}


def dhash(im):
    try:
        px = list(im.convert("L").resize((9, 8)).getdata())
        return "".join("1" if px[r*9+c] > px[r*9+c+1] else "0" for r in range(8) for c in range(8))
    except Exception:
        return ""


def seed_existing():
    rows = []
    for d in sorted(SRC.iterdir()):
        if not d.is_dir():
            continue
        sp = d.name
        dst_dir = IMG / sp
        dst_dir.mkdir(parents=True, exist_ok=True)
        for p in sorted(list(d.glob("*.jpg")) + list(d.glob("*.png"))):
            dst = dst_dir / f"seed_{p.name}"
            if not dst.exists():
                shutil.copy2(p, dst)
            rows.append({"species": sp, "file": str(dst),
                         "source": "fauna_corpus_seed", "license": "existing corpus",
                         "url": "", "hash": ""})
    print(f"[benthic] seeded={len(rows)}", flush=True)
    return rows


def collect(sp):
    name = sp.replace("_", " ")
    d = get_json(INAT, {
        "q": name, "taxon_name": name, "photos": "true",
        "per_page": 100, "order_by": "id", "order": "desc", "quality_grade": "research",
    })
    out = []
    for o in d.get("results", []):
        taxon = (o.get("taxon") or {}).get("name", "")
        if not taxon.lower().startswith(name.split()[0].lower()):
            continue
        for ph in (o.get("photos") or [])[:2]:
            lic = ph.get("license_code") or ""
            if not lic.lower().startswith("cc"):
                continue
            u = ph.get("url", "").replace("/square.", "/medium.")
            if u:
                out.append({"url": u, "license": lic, "src": "inat",
                            "id": f"{o['id']}_{ph.get('id')}"})
    return out[:TARGET * 2]


def download(cand, sp, have, lock):
    try:
        r = requests.get(cand["url"], headers=UA, timeout=30)
        r.raise_for_status()
        im = Image.open(io.BytesIO(r.content)).convert("RGB")
        if im.width < 180 or im.height < 180:
            return None
        h = dhash(im)
        with lock:
            if h in have:
                return None
            have.add(h)
        dst = IMG / sp / f"inat_{cand['id']}.jpg"
        im.save(dst, quality=90)
        return {"species": sp, "file": str(dst), "source": "inat",
                "license": cand["license"], "url": cand["url"], "hash": h}
    except Exception:
        return None


def main():
    rows = seed_existing()
    have = set(dhash(Image.open(r["file"])) for r in rows if Path(r["file"]).exists())
    import threading
    lock = threading.Lock()
    species = sorted(set(r["species"] for r in rows))
    total_added = 0
    for i, sp in enumerate(species):
        existing = sum(1 for r in rows if r["species"] == sp)
        if existing >= TARGET:
            continue
        cands = collect(sp)
        added = 0
        if cands:
            with ThreadPoolExecutor(max_workers=6) as ex:
                futs = [ex.submit(download, c, sp, have, lock) for c in cands]
                for f in as_completed(futs):
                    rec = f.result()
                    if rec:
                        rows.append(rec)
                        added += 1
        total_added += added
        if (i + 1) % 10 == 0:
            print(f"[benthic] {i+1}/{len(species)} species, +{total_added} images", flush=True)

    MANIFEST.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows), encoding="utf-8")
    from collections import Counter
    cnt = Counter(r["species"] for r in rows)
    report = {
        "total": len(rows), "species": len(cnt),
        "min_per_species": min(cnt.values()), "max_per_species": max(cnt.values()),
        "species_under_40": sum(1 for v in cnt.values() if v < 40),
        "by_source": dict(Counter(r["source"] for r in rows)),
    }
    (OUT / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2), flush=True)


if __name__ == "__main__":
    main()
