#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
fetch_species_eval.py —— 拉取种级标注图（iNaturalist 研究级）
==============================================================
目的：给种级识别一个**真实、可复核**的评测集，而不是自说自话。
来源：iNaturalist 开放 API（research grade、有照片、CC 授权），按学名检索。
落地：`data/species_eval/{学名}/{observation_id}.jpg`（512px 方图）
评测：`eval_species_id.py` 用这些图算 top-1 / top-3，并训练少样本探针。

用法：
    python scripts/fetch_species_eval.py --per-species 10
"""
from __future__ import annotations

import argparse
import json
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "species_eval"
S = requests.Session()
S.headers.update({"User-Agent": "blue-coral-guardian/1.0 (research)"})

TARGETS = [
    "Acropora digitifera", "Acropora humilis", "Acropora millepora", "Acropora formosa",
    "Acropora hyacinthus", "Pocillopora damicornis", "Montipora digitata", "Porites lutea",
    "Porites lobata", "Favites abdita", "Goniastrea retiformis", "Fungia fungites",
    "Galaxea fascicularis", "Euphyllia ancora", "Plerogyra sinuosa", "Turbinaria mesenterina",
    "Pavona cactus", "Seriatopora hystrix", "Stylophora pistillata", "Millepora dichotoma",
    "Acropora valida", "Acropora nasuta", "Dipsastraea speciosa", "Echinopora lamellosa",
]


def search(name: str, per: int) -> list[dict]:
    url = "https://api.inaturalist.org/v1/observations"
    params = {"taxon_name": name, "quality_grade": "research", "photos": "true",
              "per_page": min(per * 2, 30), "order_by": "votes", "license": "cc0,cc-by,cc-by-nc"}
    for _ in range(3):
        try:
            r = S.get(url, params=params, timeout=40)
            if r.status_code == 200:
                out = []
                for o in r.json().get("results", []):
                    photos = o.get("photos") or []
                    if not photos:
                        continue
                    u = photos[0].get("url") or ""
                    if not u:
                        continue
                    big = u.replace("square", "medium")
                    out.append({"id": o["id"], "url": big, "license": photos[0].get("license_code"),
                                "observed": o.get("observed_on"), "place": (o.get("place_guess") or "")[:60]})
                return out
            time.sleep(2)
        except Exception:
            time.sleep(2)
    return []


def download(item: dict, dest: Path) -> bool:
    if dest.exists() and dest.stat().st_size > 8000:
        return True
    for _ in range(2):
        try:
            r = S.get(item["url"], timeout=60)
            if r.status_code == 200 and len(r.content) > 8000:
                dest.write_bytes(r.content)
                return True
        except Exception:
            time.sleep(1)
    return False


def one(name: str, per: int) -> dict:
    d = OUT / name.replace(" ", "_")
    d.mkdir(parents=True, exist_ok=True)
    items = search(name, per)
    got = 0
    meta = []
    for it in items:
        if got >= per:
            break
        dest = d / f"{it['id']}.jpg"
        if download(it, dest):
            got += 1
            meta.append({**it, "file": dest.name})
    (d / "_meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    return {"species": name, "images": got}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--per-species", type=int, default=10)
    ap.add_argument("--workers", type=int, default=5)
    args = ap.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    rows = []
    with ThreadPoolExecutor(max_workers=args.workers) as ex:
        futs = {ex.submit(one, n, args.per_species): n for n in TARGETS}
        for fu in as_completed(futs):
            try:
                r = fu.result()
                rows.append(r)
                print(f"{r['species']:<28} {r['images']} 张", flush=True)
            except Exception as e:
                print(f"{futs[fu]} 失败 {type(e).__name__}: {e}", flush=True)
    ok = sum(1 for r in rows if r["images"] >= 4)
    print(f"完成：{ok}/{len(TARGETS)} 个物种有 ≥4 张图，用时 {round(time.time()-t0)}s → {OUT}")


if __name__ == "__main__":
    main()
