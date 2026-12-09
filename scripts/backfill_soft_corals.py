#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""给新补的软珊瑚/生态修复种抓真实照片到 species_corpus（训练+图鉴双补）。
精确学名匹配优先，失败退回近似；每个种最多 TARGET 张；全程超时保护。
"""
import json, time, argparse, sqlite3
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor, as_completed
import urllib.request, urllib.parse

ROOT = Path(__file__).resolve().parent.parent
CORPUS = ROOT / "data" / "species_corpus"
DB = ROOT / "data" / "corals" / "corals.db"
API = "https://api.inaturalist.org/v1"
UA = "CoralGuard/2.0 (soft coral photo backfill)"
TARGET = 10
LOG = ROOT.parent / "logs" / "backfill_soft_corals.log"


def log(m):
    line = f"[{time.strftime('%H:%M:%S')}] {m}"
    print(line, flush=True)
    try:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


def _get(url, timeout=12):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)


def find_taxon(latin):
    """精确匹配学名 → 返回 taxon id；失败返回 None。"""
    try:
        u = API + "/taxa?q=" + urllib.parse.quote(latin) + "&per_page=10"
        d = _get(u)
        for t in d.get("results", []):
            if str(t.get("name", "")).strip().lower() == latin.strip().lower():
                return t.get("id")
        # 退回第一个 rank=species 的结果
        for t in d.get("results", []):
            if t.get("rank") == "species":
                return t.get("id")
    except Exception as e:
        log(f"  taxon 查询失败 {latin}: {type(e).__name__}")
    return None


def grab_photos(latin):
    folder = CORPUS / latin.replace(" ", "_")
    folder.mkdir(parents=True, exist_ok=True)
    have = len(list(folder.glob("*.jpg")))
    if have >= TARGET:
        return latin, have, "skip-enough"
    tid = find_taxon(latin)
    if not tid:
        return latin, have, "no-taxon"
    try:
        u = (API + "/observations?taxon_id=" + str(tid) +
             "&photos=true&quality_grade=research&per_page=30&order_by=votes")
        d = _get(u, timeout=18)
        saved = have
        for ob in d.get("results", []):
            for ph in ob.get("photos", []):
                if saved >= TARGET:
                    break
                url = str(ph.get("url", "")).replace("square", "medium")
                if not url:
                    continue
                try:
                    req = urllib.request.Request(url, headers={"User-Agent": UA})
                    with urllib.request.urlopen(req, timeout=10) as r:
                        data = r.read()
                    if len(data) < 3000:
                        continue
                    (folder / f"inat_{tid}_{saved:02d}.jpg").write_bytes(data)
                    saved += 1
                except Exception:
                    continue
            if saved >= TARGET:
                break
        return latin, saved, "ok" if saved > have else "no-photo"
    except Exception as e:
        return latin, have, f"err:{type(e).__name__}"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0, help="只处理前 N 个（0=全部）")
    ap.add_argument("--workers", type=int, default=4)
    args = ap.parse_args()
    con = sqlite3.connect(str(DB))
    # 只处理带"水族造景"或"生态修复"标签且照片不足的种
    rows = [str(r[0]).strip() for r in con.execute(
        "SELECT latin FROM corals WHERE tags LIKE '%水族造景%' OR tags LIKE '%生态修复%'")]
    con.close()
    todo = []
    for latin in rows:
        if not latin or "spp" in latin.lower() or "多态" in latin:
            continue
        folder = CORPUS / latin.replace(" ", "_")
        have = len(list(folder.glob("*.jpg"))) if folder.exists() else 0
        if have < TARGET:
            todo.append(latin)
    if args.limit:
        todo = todo[:args.limit]
    log(f"待补图 {len(todo)} 种（目标每种 {TARGET} 张）")
    ok = 0
    with ThreadPoolExecutor(max_workers=args.workers) as ex:
        futs = {ex.submit(grab_photos, l): l for l in todo}
        for f in as_completed(futs):
            latin, n, status = f.result()
            if n >= 6:
                ok += 1
            log(f"  {latin[:36]:36} {n:2d} 张  {status}")
    log(f"完成：{ok}/{len(todo)} 种达到 ≥6 张")


if __name__ == "__main__":
    main()
