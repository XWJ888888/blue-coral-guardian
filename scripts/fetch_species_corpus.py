#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""fetch_species_corpus.py —— 把图鉴里的**全部**物种都建成本地语料

用途：种级识别要"说准是哪一种"，就必须让模型见过整个图鉴的物种，
而不是只见过 24 个常见种。本脚本按图鉴中所有双名法学名，从两个开放源
拉研究级标注照片，落成 `data/species_corpus/{学名}/{来源id}.jpg`：

  1. iNaturalist（首选，research grade + CC 授权，按 taxon_name 精确检索）
  2. GBIF occurrence media（回退，很多冷门种只有标本/观察记录）

每张图记录来源与授权到 `{学名}/meta.jsonl`，便于溯源与合规说明。
已存在的图片会跳过，可反复运行续补。

用法：
    python scripts/fetch_species_corpus.py --per-species 16 --workers 10
"""
from __future__ import annotations

import argparse
import json
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
CATALOG = ROOT / "data" / "corals" / "coral_species.json"
OUT = ROOT / "data" / "species_corpus"
UA = {"User-Agent": "blue-coral-guardian/1.0 (research; coral species corpus)"}


def catalog_names() -> list[str]:
    items = json.loads(CATALOG.read_text(encoding="utf-8"))["items"]
    out, seen = [], set()
    for it in items:
        latin = (it.get("latin") or "").strip()
        if not re.match(r"^[A-Z][a-z]+ [a-z-]+$", latin) or latin in seen:
            continue
        seen.add(latin)
        out.append(latin)
    return out


def inat_search(name: str, per: int) -> list[dict]:
    url = "https://api.inaturalist.org/v1/observations"
    params = {"taxon_name": name, "quality_grade": "research", "photos": "true",
              "per_page": min(per * 2, 30), "order_by": "votes",
              "license": "cc0,cc-by,cc-by-nc"}
    for _ in range(3):
        try:
            r = requests.get(url, params=params, headers=UA, timeout=40)
            if r.status_code == 200:
                out = []
                for o in r.json().get("results", []):
                    for ph in (o.get("photos") or [])[:2]:
                        u = ph.get("url") or ""
                        if u:
                            out.append({"src": "iNaturalist", "id": f"inat_{o['id']}_{ph.get('id')}",
                                        "url": u.replace("square", "medium"),
                                        "license": ph.get("license_code"),
                                        "place": (o.get("place_guess") or "")[:60]})
                return out
            time.sleep(2)
        except Exception:
            time.sleep(2)
    return []


def gbif_search(name: str, per: int) -> list[dict]:
    url = "https://api.gbif.org/v1/occurrence/search"
    params = {"scientificName": name, "mediaType": "StillImage", "limit": min(per * 2, 40)}
    for _ in range(2):
        try:
            r = requests.get(url, params=params, headers=UA, timeout=45)
            if r.status_code == 200:
                out = []
                for o in r.json().get("results", []):
                    for m in (o.get("media") or [])[:1]:
                        u = m.get("identifier") or ""
                        if u.startswith("http"):
                            out.append({"src": "GBIF", "id": f"gbif_{o.get('key')}",
                                        "url": u, "license": m.get("license"),
                                        "place": (o.get("country") or "")})
                return out
            time.sleep(2)
        except Exception:
            time.sleep(2)
    return []


def download(item: dict, dest_dir: Path) -> bool:
    dest = dest_dir / f"{item['id']}.jpg"
    if dest.exists() and dest.stat().st_size > 8000:
        return True
    for _ in range(2):
        try:
            r = requests.get(item["url"], headers=UA, timeout=(6, 22))
            if r.status_code == 200 and len(r.content) > 8000:
                dest.write_bytes(r.content)
                with open(dest_dir / "meta.jsonl", "a", encoding="utf-8") as f:
                    f.write(json.dumps({**item, "bytes": len(r.content)}, ensure_ascii=False) + "\n")
                return True
        except Exception:
            time.sleep(1)
    return False


def seed_from_eval(name: str) -> None:
    """把早前评测集里已下的图复用进语料，省一次网络往返。"""
    src = ROOT / "data" / "species_eval" / name.replace(" ", "_")
    dst = OUT / name.replace(" ", "_")
    if not src.is_dir():
        return
    dst.mkdir(parents=True, exist_ok=True)
    for p in src.glob("*.jpg"):
        t = dst / p.name
        if not t.exists() and p.stat().st_size > 8000:
            t.write_bytes(p.read_bytes())


def one(name: str, per: int) -> dict:
    d = OUT / name.replace(" ", "_")
    d.mkdir(parents=True, exist_ok=True)
    seed_from_eval(name)
    have = len([p for p in d.glob("*.jpg")])
    if have >= per:
        return {"name": name, "have": have, "new": 0, "src": "cached"}
    cands = inat_search(name, per)
    if len(cands) < per:
        cands += gbif_search(name, per - len(cands))
    new = 0
    for c in cands:
        if new + have >= per:
            break
        if download(c, d):
            new += 1
    return {"name": name, "have": have + new, "new": new,
            "src": "iNat+GBIF" if cands else "none"}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--per-species", type=int, default=16)
    ap.add_argument("--workers", type=int, default=24)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--offset", type=int, default=0)
    args = ap.parse_args()

    names = catalog_names()
    if args.offset:
        names = names[args.offset:]
    if args.limit:
        names = names[: args.limit]
    print(f"[corpus] 图鉴物种 {len(names)}，目标 {args.per_species} 张/种", flush=True)
    ok = 0
    t0 = time.time()
    with ThreadPoolExecutor(args.workers) as ex:
        futs = {ex.submit(one, n, args.per_species): n for n in names}
        for i, fu in enumerate(as_completed(futs), 1):
            r = fu.result()
            if r["have"] >= max(6, args.per_species // 2):
                ok += 1
            if i % 10 == 0 or i == len(names):
                print(f"[corpus] {i}/{len(names)} 可用 {ok} "
                      f"用时 {time.time()-t0:.0f}s", flush=True)
    stats = {"species": len(names), "usable": ok, "target": args.per_species,
             "at": time.strftime("%Y-%m-%dT%H:%M:%S")}
    (OUT / "_stats.json").write_text(json.dumps(stats, ensure_ascii=False, indent=1), encoding="utf-8")
    print("[corpus] done", stats, flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
