#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""白化多场景补抓：iNaturalist（CC照片）+ Wikimedia Commons（CC/PD）。

仅下载带明确开放许可证的图片；用 dhash 与已清洗库去重；记录来源/许可证/URL。
输出：DATA/bleach_grade_v1/incoming/ 与 incoming/meta.jsonl
"""
from __future__ import annotations

import html
import io
import json
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import numpy as np
import requests
from PIL import Image

REPO = Path("D:/blue-coral-guardian")
CLEAN = REPO / "DATA" / "bleach_grade_v1"
INC = CLEAN / "incoming"
INC.mkdir(parents=True, exist_ok=True)
META = INC / "meta.jsonl"
UA = {"User-Agent": "blue-coral-guardian/1.0 (research; CC-licensed coral bleaching corpus)"}
INAT = "https://api.inaturalist.org/v1/observations"
COMMONS = "https://commons.wikimedia.org/w/api.php"
MAX_TOTAL = 700


def get_json(url, params, tries=4, timeout=45):
    for i in range(tries):
        try:
            r = requests.get(url, params=params, headers=UA, timeout=timeout)
            r.raise_for_status()
            return r.json()
        except Exception as e:
            if i == tries - 1:
                print(f"[warn] GET failed {url}: {e}", flush=True)
                return {}
            time.sleep(1.5 * (i + 1))
    return {}


def dhash(im):
    try:
        px = list(im.convert("L").resize((9, 8)).getdata())
        return "".join("1" if px[r * 9 + c] > px[r * 9 + c + 1] else "0"
                       for r in range(8) for c in range(8))
    except Exception:
        return ""


def load_hashes():
    hs = set()
    for p in CLEAN.rglob("*.jpg"):
        if INC in p.parents:
            continue
        try:
            hs.add(dhash(Image.open(p)))
        except Exception:
            pass
    if META.exists():
        for l in META.read_text(encoding="utf-8").splitlines():
            try:
                hs.add(json.loads(l)["hash"])
            except Exception:
                pass
    return hs


def fetch_one(cand, have, lock):
    url = cand["url"]
    try:
        r = requests.get(url, headers=UA, timeout=35)
        r.raise_for_status()
        im = Image.open(io.BytesIO(r.content)).convert("RGB")
        if im.width < 180 or im.height < 180:
            return None
        h = dhash(im)
        with lock:
            if h in have:
                return None
            have.add(h)
        name = f"{cand['src']}_{cand['id']}.jpg"
        dest = INC / name
        im.save(dest, quality=90)
        rec = {**cand, "hash": h, "path": str(dest), "file": name,
               "size": [im.width, im.height], "fetched_at": time.strftime("%Y-%m-%d %H:%M:%S")}
        return rec
    except Exception:
        return None


def collect_inat():
    out = []
    queries = ["bleached coral", "coral bleaching", "bleaching coral",
               "pale coral", "dead coral", "coral aquarium bleached",
               "turbid coral reef"]
    for q in queries:
        page = 1
        for _ in range(3):
            d = get_json(INAT, {
                "q": q, "photos": "true", "per_page": 200, "page": page,
                "order_by": "id", "order": "desc",
            })
            res = d.get("results", [])
            if not res:
                break
            for o in res:
                scene = "aquarium" if ("aquarium" in (o.get("description") or "").lower()) else (
                    "turbid" if ("turbid" in (o.get("description") or "").lower()) else "reef")
                for ph in (o.get("photos") or [])[:2]:
                    lic = ph.get("license_code") or ""
                    if not lic.lower().startswith("cc"):
                        continue
                    u = ph.get("url", "").replace("/square.", "/medium.")
                    if not u:
                        continue
                    out.append({
                        "src": "inat_bleach", "id": f"{o['id']}_{ph.get('id')}",
                        "url": u, "license": lic, "scene": scene,
                        "query": q, "taxon": (o.get("taxon") or {}).get("name", ""),
                        "description": (o.get("description") or "")[:200],
                    })
            if len(res) < 200:
                break
            page += 1
            time.sleep(0.3)
        print(f"[inat] q={q!r} candidates={len(out)}", flush=True)
    # 项目源
    d = get_json(INAT, {"project_id": 221456, "photos": "true", "per_page": 200,
                        "order_by": "id", "order": "desc"})
    for o in d.get("results", []):
        for ph in (o.get("photos") or [])[:2]:
            lic = ph.get("license_code") or ""
            if lic.lower().startswith("cc"):
                out.append({
                    "src": "inat_project", "id": f"{o['id']}_{ph.get('id')}",
                    "url": ph.get("url", "").replace("/square.", "/medium."),
                    "license": lic, "scene": "reef", "query": "project:221456",
                    "taxon": (o.get("taxon") or {}).get("name", ""),
                    "description": (o.get("description") or "")[:200],
                })
    return out


def clean_license(s):
    return re.sub(r"<[^>]+>", "", html.unescape(s or "")).strip()


def collect_commons():
    cats = ["Coral bleaching", "Bleached coral",
            "Coral bleaching at the Great Barrier Reef"]
    out = []
    for cat in cats:
        cont = None
        for _ in range(2):
            params = {
                "action": "query", "generator": "categorymembers",
                "gcmtitle": "Category:" + cat, "gcmtype": "file", "gcmlimit": 100,
                "prop": "imageinfo", "iiprop": "url|extmetadata",
                "iiurlwidth": 800, "format": "json",
            }
            if cont:
                params["gcmcontinue"] = cont
            d = get_json(COMMONS, params)
            for pg in d.get("query", {}).get("pages", {}).values():
                ii = (pg.get("imageinfo") or [{}])[0]
                meta = ii.get("extmetadata") or {}
                lic = clean_license((meta.get("LicenseShortName") or {}).get("value", ""))
                if not re.search(r"CC|Creative Commons|Public domain|PD-", lic, re.I):
                    continue
                u = ii.get("thumburl") or ii.get("url")
                if not u:
                    continue
                out.append({
                    "src": "commons", "id": re.sub(r"[^A-Za-z0-9_]", "_", pg.get("title", ""))[:90],
                    "url": u, "license": lic, "scene": "reef", "query": "cat:" + cat,
                    "taxon": "", "description": clean_license((meta.get("ImageDescription") or {}).get("value", ""))[:150],
                })
            cont = d.get("continue", {}).get("gcmcontinue")
            if not cont:
                break
            time.sleep(0.3)
        print(f"[commons] cat={cat!r} candidates={len(out)}", flush=True)
    return out


def main():
    have = load_hashes()
    print(f"[crawl] existing hashes={len(have)}", flush=True)
    cands = collect_inat() + collect_commons()
    # 去重候选
    seen = set()
    cands = [c for c in cands if not (c["id"] in seen or seen.add(c["id"]))][:MAX_TOTAL * 2]
    print(f"[crawl] candidates={len(cands)}", flush=True)

    import threading
    lock = threading.Lock()
    added = 0
    with ThreadPoolExecutor(max_workers=8) as ex:
        futs = [ex.submit(fetch_one, c, have, lock) for c in cands]
        for f in as_completed(futs):
            rec = f.result()
            if rec:
                added += 1
                with META.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
                if added % 25 == 0:
                    print(f"[crawl] added={added}", flush=True)
            if added >= MAX_TOTAL:
                for other in futs:
                    other.cancel()
                break
    print(f"[crawl] DONE added={added} -> {INC}", flush=True)


if __name__ == "__main__":
    main()
