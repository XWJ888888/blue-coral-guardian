#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
build_species_prior.py —— 种级区域先验（GBIF 出现记录）
========================================================
种级识别最怕「图鉴里有、但这片海里没有」。本脚本用 GBIF 的开放 occurrence
接口统计每个物种在**南海 + 珊瑚金三角**（lat −12~25、lon 95~160）的出现记录数，
给出区域先验 P(region|species)，用于给 BioCLIP 的种级打分加权。

同时用 WoRMS 校验学名是否为「accepted」，把异名/未接受的条目标出来（不删，
只在结果里降权），避免用过期学名做提示词。

产物：data/agent/species_prior.json
    {"bbox": ..., "builtAt": ..., "species": {"Acropora digitifera": {"region": 2738,
      "global": 5123, "prior": 0.62, "worms": {"status": "accepted", "aphiaId": 207045}}}}
"""
from __future__ import annotations

import json
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
CATALOG = ROOT / "data" / "corals" / "coral_species.json"
OUT = ROOT / "data" / "agent" / "species_prior.json"

BBOX = {"latMin": -12.0, "latMax": 25.0, "lonMin": 95.0, "lonMax": 160.0}
S = requests.Session()
S.headers.update({"User-Agent": "blue-coral-guardian/1.0 (research; contact: local)"})


def species_list() -> list[dict]:
    d = json.loads(CATALOG.read_text(encoding="utf-8"))["items"]
    out = []
    for it in d:
        latin = (it.get("latin") or "").strip()
        if not re.match(r"^[A-Z][a-z]+ [a-z-]+$", latin):
            continue
        out.append({"latin": latin, "nameCn": it.get("name"), "genus": it.get("genus"),
                    "family": it.get("family"), "risk": it.get("bleachingRisk"),
                    "form": it.get("formCn") or it.get("form")})
    return out


def gbif_count(name: str, bbox: bool) -> int | None:
    params = {"scientificName": name, "limit": 0}
    if bbox:
        params["decimalLatitude"] = f"{BBOX['latMin']},{BBOX['latMax']}"
        params["decimalLongitude"] = f"{BBOX['lonMin']},{BBOX['lonMax']}"
    for _ in range(3):
        try:
            r = S.get("https://api.gbif.org/v1/occurrence/search", params=params, timeout=30)
            if r.status_code == 200:
                return int(r.json().get("count", 0))
            time.sleep(1.5)
        except Exception:
            time.sleep(1.5)
    return None


def worms(name: str) -> dict:
    try:
        r = S.get("https://www.marinespecies.org/rest/AphiaRecordsByName/" + name.replace(" ", "%20"),
                  params={"like": "false", "marine_only": "true"}, timeout=30)
        if r.status_code == 200:
            rec = (r.json() or [{}])[0]
            return {"status": rec.get("status"), "aphiaId": rec.get("AphiaID"),
                    "validName": rec.get("valid_name"), "rank": rec.get("rank")}
    except Exception:
        pass
    return {}


def one(sp: dict) -> dict:
    latin = sp["latin"]
    reg = gbif_count(latin, True)
    glob = gbif_count(latin, False)
    w = worms(latin)
    prior = None
    if reg is not None and glob:
        prior = round(reg / max(glob, 1), 4)
    return {**sp, "regionCount": reg, "globalCount": glob, "prior": prior, "worms": w}


def main():
    sps = species_list()
    print(f"物种 {len(sps)} 个，开始查 GBIF / WoRMS …")
    files = {}
    with ThreadPoolExecutor(max_workers=6) as ex:
        futs = {ex.submit(one, s): s for s in sps}
        n = 0
        for fu in as_completed(futs):
            s = futs[fu]
            n += 1
            try:
                r = fu.result()
                files[s["latin"]] = r
                if n % 20 == 0:
                    print(f"  {n}/{len(sps)} …", flush=True)
            except Exception as e:
                print(f"  {s['latin']} 失败 {type(e).__name__}: {e}")
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps({
        "bbox": BBOX,
        "builtAt": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "source": "GBIF occurrence API + WoRMS REST",
        "species": files,
    }, ensure_ascii=False, indent=1), encoding="utf-8")
    ok = sum(1 for v in files.values() if (v.get("regionCount") or 0) > 0)
    acc = sum(1 for v in files.values() if (v.get("worms") or {}).get("status") == "accepted")
    print(f"完成：{len(files)} 物种，区域有记录 {ok}，WoRMS accepted {acc} → {OUT}")


if __name__ == "__main__":
    main()
