#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""构建珊瑚天敌库：在 fauna_corpus 已有图片基础上，按天敌物种清单合规补抓。

输出：DATA/predator_library/
  images/{species}/  图片（已有 + 新抓）
  manifest.jsonl     每图来源/许可证/威胁级
  report.json
"""
from __future__ import annotations

import io
import json
import re
import shutil
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import numpy as np
import requests
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent))
from predator_taxa import PREDATORS  # noqa: E402

REPO = Path("D:/blue-coral-guardian")
SRC = REPO / "CODE/data/fauna_corpus"
OUT = REPO / "DATA/predator_library"
IMG = OUT / "images"
IMG.mkdir(parents=True, exist_ok=True)
MANIFEST = OUT / "manifest.jsonl"
UA = {"User-Agent": "blue-coral-guardian/1.0 (research; CC-licensed coral predator corpus)"}
INAT = "https://api.inaturalist.org/v1/observations"
TARGET_PER_SPECIES = 80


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
    """把 fauna_corpus 中已有的天敌物种图片拷入，作为种子。"""
    n = 0
    rows = []
    for sp, (cn, threat, group, inat) in PREDATORS.items():
        src_dir = SRC / sp
        dst_dir = IMG / sp
        dst_dir.mkdir(parents=True, exist_ok=True)
        if not src_dir.exists():
            continue
        for p in sorted(list(src_dir.glob("*.jpg")) + list(src_dir.glob("*.png"))):
            dst = dst_dir / f"seed_{p.name}"
            if not dst.exists():
                shutil.copy2(p, dst)
            rows.append({
                "species": sp, "cn": cn, "threat": threat, "group": group,
                "file": str(dst), "source": "fauna_corpus_seed", "license": "existing corpus",
                "url": "", "hash": "",
            })
            n += 1
    print(f"[predator] seeded={n}", flush=True)
    return rows


def collect_candidates(sp, inat_name, have):
    cands = []
    d = get_json(INAT, {
        "q": inat_name, "taxon_name": inat_name, "photos": "true",
        "per_page": 100, "order_by": "id", "order": "desc", "quality_grade": "research",
    })
    for o in d.get("results", []):
        taxon = (o.get("taxon") or {}).get("name", "")
        if not taxon.lower().startswith(inat_name.split()[0].lower()):
            continue
        for ph in (o.get("photos") or [])[:2]:
            lic = ph.get("license_code") or ""
            if not lic.lower().startswith("cc"):
                continue
            u = ph.get("url", "").replace("/square.", "/medium.")
            if not u:
                continue
            cands.append({"url": u, "license": lic, "src": "inat",
                          "id": f"{o['id']}_{ph.get('id')}"})
    return cands[:TARGET_PER_SPECIES * 2]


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
                "license": cand["license"], "url": cand["url"],
                "hash": h, "id": cand["id"]}
    except Exception:
        return None


def main():
    rows = seed_existing()
    have = set(dhash(Image.open(r["file"])) for r in rows if Path(r["file"]).exists())
    import threading
    lock = threading.Lock()

    for sp, (cn, threat, group, inat) in PREDATORS.items():
        existing = sum(1 for r in rows if r["species"] == sp)
        if existing >= TARGET_PER_SPECIES:
            print(f"[predator] {sp}: skip (existing {existing})", flush=True)
            continue
        cands = collect_candidates(sp, inat, have)
        if not cands:
            print(f"[predator] {sp}: no candidates", flush=True)
            continue
        added = 0
        with ThreadPoolExecutor(max_workers=6) as ex:
            futs = [ex.submit(download, c, sp, have, lock) for c in cands]
            for f in as_completed(futs):
                rec = f.result()
                if rec:
                    rec.update({"cn": cn, "threat": threat, "group": group})
                    rows.append(rec)
                    added += 1
        print(f"[predator] {sp}: +{added} total={existing+added}", flush=True)

    # 补充威胁级字段到种子行
    for r in rows:
        if r["species"] in PREDATORS:
            cn, threat, group, _ = PREDATORS[r["species"]]
            r.setdefault("cn", cn)
            r.setdefault("threat", threat)
            r.setdefault("group", group)

    MANIFEST.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows), encoding="utf-8")
    from collections import Counter
    report = {
        "total": len(rows),
        "species": len(set(r["species"] for r in rows)),
        "by_threat": dict(Counter(r.get("threat", "?") for r in rows)),
        "by_source": dict(Counter(r["source"] for r in rows)),
        "note": "威胁级 primary/secondary/occasional 依据文献；非天敌物种未纳入",
    }
    (OUT / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2), flush=True)


if __name__ == "__main__":
    main()
