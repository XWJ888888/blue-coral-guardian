#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""长棘海星数据抓取（并发版）：iNat Acanthaster planci + 本地珊瑚对照"""
import concurrent.futures as cf
import io
import random
import re
import shutil
import sys
import time
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "cots"
POS, NEG = OUT / "cots", OUT / "coral"
CORPUS = ROOT / "data" / "species_corpus"
UA = {"User-Agent": "BlueCoralGuardian-research/1.0"}


def fetch_url(item):
    url, dest = item
    if dest.exists() and dest.stat().st_size > 5000:
        return True
    try:
        r = requests.get(url, headers=UA, timeout=(5, 15))
        if r.status_code == 200 and len(r.content) > 5000:
            dest.write_bytes(r.content)
            return True
    except Exception:
        pass
    return False


def main() -> int:
    per = int(sys.argv[sys.argv.index("--per") + 1]) if "--per" in sys.argv else 80
    POS.mkdir(parents=True, exist_ok=True)
    NEG.mkdir(parents=True, exist_ok=True)
    r = requests.get("https://api.inaturalist.org/v1/observations",
                     params={"taxon_id": 50915, "quality_grade": "research",
                             "photos": "true", "per_page": 200},
                     headers=UA, timeout=45)
    r.raise_for_status()
    jobs = []
    for o in r.json().get("results", []):
        for ph in o.get("photos") or []:
            url = re.sub(r"/square\.", "/medium.", ph.get("medium_url") or ph.get("url") or "")
            if url:
                jobs.append((url, POS / f"inat_{o['id']}_{ph['id']}.jpg"))
        if len(jobs) >= per * 2:
            break
    print(f"候选 {len(jobs)}，并发下载…", flush=True)
    with cf.ThreadPoolExecutor(max_workers=12) as ex:
        results = list(ex.map(fetch_url, jobs[:per * 2]))
    got = sum(results)
    print(f"COTS 实得 {got}", flush=True)

    imgs = sorted(CORPUS.glob("*/*.jpg"))
    random.Random(42).shuffle(imgs)
    for p in imgs[:per]:
        dest = NEG / p.name
        if not dest.exists():
            shutil.copy(p, dest)
    print(f"完成：COTS {len(list(POS.glob('*.jpg')))} / 珊瑚对照 {len(list(NEG.glob('*.jpg')))}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
