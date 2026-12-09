#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""expand_species_full.py —— 把图鉴扩充到「最全石珊瑚目」并抓取多角度训练照片

数据流（三步，可单独跑，幂等可断点续传）：
  1) taxa     : 从 iNaturalist 拉石珊瑚目(Scleractinia=47532)全部 species，
                与现有图鉴按拉丁名去重，生成新增条目 -> data/corals/expanded_species.json
  2) photos   : 为每个物种抓 N 张研究级真实照片 -> data/species_corpus/{拉丁名下划线}/*.jpg
                （供 train_species_probe.py 按特征训练）
  3) import   : 用 coral_catalog.py 的 import 逻辑把新增条目灌入 corals.db

用法：
  python scripts/expand_species_full.py taxa   --target 445
  python scripts/expand_species_full.py photos --per-species 12 --workers 8
  python scripts/expand_species_full.py import
  python scripts/expand_species_full.py status
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import json
import re
import sqlite3
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CORALS = ROOT / "data" / "corals"
CORPUS = ROOT / "data" / "species_corpus"
DB = CORALS / "corals.db"
SEED = CORALS / "coral_species.json"
EXPANDED = CORALS / "expanded_species.json"
TAXA_CACHE = CORALS / "inat_taxa_cache.json"

API = "https://api.inaturalist.org/v1"
SCLERACTINIA = 47532
UA = "CoralGuardResearch/1.0 (coral reef conservation; contact: coral-research@example.org)"

# 属名 -> 中文（常见造礁珊瑚属）；种级中文名 iNaturalist 大多没有，用「属中文 + 种加词译名/学名」
GENUS_CN = {
    "Acropora":"鹿角珊瑚属","Porites":"滨珊瑚属","Montipora":"蔷薇珊瑚属",
    "Pocillopora":"杯形珊瑚属","Favia":"蜂巢珊瑚属","Favites":"角蜂巢珊瑚属",
    "Platygyra":"扁脑珊瑚属","Porites":"滨珊瑚属","Goniopora":"脑纹珊瑚属",
    "Euphyllia":"泡珊瑚属","Turbinaria":"盘珊瑚属","Fungia":"石芝珊瑚属",
    "Herpolitha":"岩芝珊瑚属","Sarcophyton":"肉芝软珊瑚属","Lobophytum":"肾形软珊瑚属",
    "Sinularia":"棘穗软珊瑚属","Cladiella":"短指软珊瑚属","Capnella":"棘穗软珊瑚属",
    "Montastraea":"脑珊瑚属","Orbicella":"星脑珊瑚属","Diploria":"脑纹珊瑚属",
    "Ctenactis":"梳齿珊瑚属","Heliofungia":"日轮珊瑚属",
    "Cyphastrea":"刺柄珊瑚属","Leptastrea":"薄层珊瑚属","Echinopora":"棘星珊瑚属",
    "Hydnophora":"滨珊瑚属","Leptoria":"褶脑珊瑚属",
    "Astreopora":"星孔珊瑚属","Alveopora":"石孔珊瑚属","Goniastrea":"角星珊瑚属",
    "Oulastrea":"角星珊瑚属","Psammocora":"沙珊瑚属","Stylophora":"柔枝珊瑚属",
    "Seriatopora":"细枝珊瑚属","Pavona":"牡丹珊瑚属","Agaricia":"薄片珊瑚属",
    "Montigyra":"蔷薇珊瑚属","Anacropora":"拟鹿角珊瑚属","Astreopora":"星孔珊瑚属",
}


def api_get(path: str, params: dict, retries: int = 5) -> dict:
    url = API + path + "?" + urllib.parse.urlencode(params)
    last = None
    for i in range(retries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
            with urllib.request.urlopen(req, timeout=90) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            last = e
            if e.code in (403, 429, 500, 502, 503, 504):
                time.sleep(min(60, 5 * (2 ** i))); continue
            raise
        except Exception as e:
            last = e; time.sleep(min(45, 3 * (i + 1)))
    raise last


def exist_latin_set() -> set:
    out = set()
    if DB.exists():
        c = sqlite3.connect(str(DB))
        out |= {r[0].strip().lower() for r in c.execute("select latin from corals") if r[0]}
        c.close()
    if SEED.exists():
        d = json.load(open(SEED, encoding="utf-8"))
        out |= {str(i.get("latin","")).strip().lower() for i in d.get("items", []) if i.get("latin")}
    return out


def fetch_all_taxa() -> list:
    """拉石珊瑚目全部 species（按观察数降序，有照片优先），带本地缓存。"""
    if TAXA_CACHE.exists():
        d = json.load(open(TAXA_CACHE, encoding="utf-8"))
        print(f"[taxa] 用缓存 {len(d)} 条")
        return d
    out, page, per = [], 1, 200
    total = None
    while True:
        d = api_get("/taxa", {
            "taxon_id": SCLERACTINIA, "rank": "species", "locale": "zh",
            "per_page": per, "page": page,
            "order_by": "observations_count", "order": "desc",
        })
        total = d.get("total_results", 0)
        res = d.get("results", [])
        for t in res:
            photo = (t.get("default_photo") or {}).get("medium_url") or ""
            out.append({
                "latin": t.get("name", ""),
                "cn": t.get("preferred_common_name") or "",
                "genus": (t.get("name", "").split() or [""])[0],
                "family": (t.get("family") or {}).get("name", "") if isinstance(t.get("family"), dict) else "",
                "photo": photo,
                "obs": t.get("observations_count", 0),
                "rank": t.get("rank", "species"),
            })
        print(f"[taxa] page {page}: +{len(res)} 累计 {len(out)}/{total}", flush=True)
        if len(out) >= total or not res:
            break
        page += 1
        if page > 30:
            break
    json.dump(out, open(TAXA_CACHE, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    return out


def make_cn(name: str, genus: str) -> str:
    """优先用 iNaturalist 中文名；否则 属中文名 + 学名（保证可读、不瞎编种加词）。"""
    g = GENUS_CN.get(genus, "")
    return (g + " " + name).strip() if g else name


def cmd_taxa(target: int):
    taxa = fetch_all_taxa()
    have = exist_latin_set()
    # 只取有照片的（能训练/能展示），按观察数降序
    cand = [t for t in taxa if t["latin"] and t["photo"] and t["latin"].strip().lower() not in have]
    print(f"[taxa] 现有 {len(have)} 种，可新增(带照片) {len(cand)} 种")
    need = max(0, target - len(have))
    pick = cand[:need]
    items = []
    seq = 10000
    for t in pick:
        latin = t["latin"]
        genus = t["genus"]
        items.append({
            "id": "inat-" + re.sub(r"[^a-z0-9]+", "-", latin.lower()).strip("-"),
            "name": t["cn"] or make_cn(latin, genus),
            "latin": latin,
            "genus": genus,
            "genusCn": GENUS_CN.get(genus, ""),
            "family": t["family"] or "石珊瑚目 Scleractinia",
            "level": "species",
            "group": "造礁石珊瑚",
            "desc": f"{t['cn'] or genus}（{latin}），石珊瑚目造礁珊瑚，iNaturalist 研究级观察记录收录。",
            "dist": "Indo-Pacific / 全球热带礁区",
            "bleachingRisk": "中",
            "reefBuilding": 1,
            "aiGenus": genus,
            "featured": 0,
            "imgKey": "",
            "imgUrl": t["photo"],
            "imageNote": "iNaturalist 研究级观察照片（CC 许可）",
            "tags": "石珊瑚,iNaturalist,新增",
            "source": "iNaturalist 研究级观察（自动扩充）",
            "seq": seq,
        })
        seq += 1
    json.dump({"schema": "expanded-v1", "count": len(items), "items": items},
              open(EXPANDED, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print(f"[taxa] 已生成 {len(items)} 条新增条目 -> {EXPANDED}")
    print(f"[taxa] 扩充后总数 = {len(have)} + {len(items)} = {len(have)+len(items)}")


def photo_url(u: str) -> str:
    # 用接口返回的 medium 原图链接（一定有效）；部分照片没有 large 版本，强制升级会 404
    return (u or "").strip()


def _dl_one(url: str, dest: Path) -> bool:
    try:
        req = urllib.request.Request(url, headers={"User-Agent": UA})
        with urllib.request.urlopen(req, timeout=15) as r:
            data = r.read()
        if len(data) < 2000:
            return False
        dest.write_bytes(data)
        return True
    except Exception:
        return False


def fetch_photos_for(t) -> tuple[str, int]:
    latin = t["latin"]
    folder = CORPUS / latin.replace(" ", "_")
    folder.mkdir(parents=True, exist_ok=True)
    have = len(list(folder.glob("*.jpg")))
    per = PHOTO_PER
    if have >= per:
        return latin, 0
    try:
        # 照片任务专用：短超时 + 不重试，失败快速跳过（有 default_photo 兜底展示）
        import urllib.parse as _up
        _url = API + "/observations?" + _up.urlencode({
            "taxon_name": latin, "photos": "true", "quality_grade": "research",
            "per_page": 30, "order_by": "created_at", "order": "desc",
        })
        _req = urllib.request.Request(_url, headers={"User-Agent": UA, "Accept": "application/json"})
        with urllib.request.urlopen(_req, timeout=15) as _r:
            d = json.load(_r)
    except Exception:
        return latin, 0
    # 收集待下载 URL（去重、跳过已存在）
    seen_ids = {p.stem for p in folder.glob("*.jpg")}
    jobs = []
    for ob in d.get("results", []):
        for ph in ob.get("photos", [])[:2]:
            pid = str(ph.get("id", ""))
            key = f"inat_{ob.get('id','')}_{pid}"
            if key in seen_ids or not pid:
                continue
            url = photo_url(ph.get("url", ""))
            if not url:
                continue
            jobs.append((url, folder / (key + ".jpg")))
            if len(jobs) >= (per - have):
                break
        if len(jobs) >= (per - have):
            break
    # 物种内并发下载
    saved = 0
    if jobs:
        with cf.ThreadPoolExecutor(max_workers=6) as ex:
            for ok in ex.map(lambda j: _dl_one(j[0], j[1]), jobs):
                saved += 1 if ok else 0
    return latin, saved


PHOTO_PER = 12


def cmd_photos(per: int, workers: int, limit: int = 0):
    global PHOTO_PER
    PHOTO_PER = per
    taxa = fetch_all_taxa()
    have = exist_latin_set()
    # 优先给「已在图鉴但照片不足」的物种补多角度照片，再给新增物种抓
    cand = [t for t in taxa if t["latin"] and t["photo"]]
    if limit:
        cand = cand[:limit]
    print(f"[photos] 目标物种 {len(cand)} 个，每个最多 {per} 张，并发 {workers}")
    done = 0; total_saved = 0
    with cf.ThreadPoolExecutor(max_workers=workers) as ex:
        futs = {ex.submit(fetch_photos_for, t): t for t in cand}
        for f in cf.as_completed(futs):
            latin, saved = f.result()
            done += 1; total_saved += saved
            if done % 10 == 0 or done == len(cand):
                print(f"[photos] {done}/{len(cand)} 本轮新增照片 {total_saved} 张", flush=True)
    print(f"[photos] 完成：本轮新增 {total_saved} 张")


def cmd_import():
    d = json.load(open(EXPANDED, encoding="utf-8"))
    items = d["items"]
    c = sqlite3.connect(str(DB))
    cols = [r[1] for r in c.execute("pragma table_info(corals)")]
    ins_cols = [k for k in cols if k in items[0]]
    ph = ",".join("?" for _ in ins_cols)
    qcols = ",".join('"' + k + '"' for k in ins_cols)
    n = 0
    for it in items:
        lat = str(it.get("latin","")).strip().lower()
        if c.execute("select 1 from corals where lower(latin)=?", (lat,)).fetchone():
            continue
        vals = [it.get(k) for k in ins_cols]
        c.execute(f'insert into corals ({qcols}) values ({ph})', vals)
        n += 1
    c.commit()
    total = c.execute("select count(*) from corals").fetchone()[0]
    c.close()
    print(f"[import] 新增 {n} 条，数据库现有 {total} 种")


def cmd_status():
    taxa = fetch_all_taxa()
    have = exist_latin_set()
    folders = [d for d in CORPUS.glob("*") if d.is_dir()]
    rich = sum(1 for d in folders if len(list(d.glob("*.jpg"))) >= 6)
    withphoto = sum(1 for d in folders if list(d.glob("*.jpg")))
    print(f"iNaturalist 石珊瑚目物种: {len(taxa)}（有照片 {sum(1 for t in taxa if t['photo'])}）")
    print(f"图鉴现有: {len(have)} 种")
    print(f"训练语料目录: {len(folders)} 类，其中 ≥6 张(可训练) {rich} 类，有照片 {withphoto} 类")
    if EXPANDED.exists():
        e = json.load(open(EXPANDED, encoding="utf-8"))
        print(f"待导入新增条目: {e.get('count')}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["taxa", "photos", "import", "status"])
    ap.add_argument("--target", type=int, default=445)
    ap.add_argument("--per-species", type=int, default=12)
    ap.add_argument("--workers", type=int, default=24)
    ap.add_argument("--limit", type=int, default=0)
    a = ap.parse_args()
    {"taxa": lambda: cmd_taxa(a.target),
     "photos": lambda: cmd_photos(a.per_species, a.workers, a.limit),
     "import": cmd_import,
     "status": cmd_status}[a.cmd]()


if __name__ == "__main__":
    main()
