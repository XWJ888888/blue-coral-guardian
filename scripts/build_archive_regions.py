#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""为应用实际使用的海区扩展 42 年 NOAA CRW 档案（1985-2026）并合并进 climate_index.json。

背景：原 42 年档案只覆盖仙本那演示区（4.0-5.0N, 118.0-119.5E），而应用默认参考点
是西沙永兴岛（16.834, 112.338）→ 历史年份兜底会落到错误海区格点。

设计：
  · 逐变量逐 90 天分块（与 cache_noaa 相同口径，断点续传）；
  · 空间 stride 5（0.25°）控制请求体积，时间逐日（保 ge4/ge8 天数口径）；
  · 年度聚合口径与 update_noaa_2026.py 一致（max/ge4/ge8/peak/官方BAA）；
  · 合并进既有 climate_index.json（格点键全局唯一，不与仙本那冲突）。
用法：
    python build_archive_regions.py --region xisha
    python build_archive_regions.py --region beibu
"""
from __future__ import annotations
import argparse
import csv
import io as _io
import json
import math
import time
from collections import Counter
from datetime import date, timedelta
from pathlib import Path

import requests

import os
ROOT = Path(os.environ.get("CORAL_ROOT", r"D:/blue-coral-guardian/CODE"))
NOAA_DIR = ROOT / "data" / "noaa"
INDEX = NOAA_DIR / "climate_index.json"


def notify_reload() -> bool:
    """每批落盘后通知本机服务热重载档案缓存（无服务时静默跳过）。"""
    import urllib.request
    try:
        req = urllib.request.Request("http://127.0.0.1:8000/xuanji/reload-archive",
                                     data=b"{}", headers={"Content-Type": "application/json"})
        urllib.request.urlopen(req, timeout=5).read()
        return True
    except Exception:
        return False
CHUNK = NOAA_DIR / "_chunks_regions"
CHUNK.mkdir(exist_ok=True)

# ⚠️ 2026-12-02 实测：coastwatch.noaa.gov 全天 500/超时（Apache 代理过载），
#    PacIOOS 镜像 dhw_5km 数据集五个变量全部 200 可用 → 改用 PacIOOS 主端点。
PACIOOS = "https://pae-paha.pacioos.hawaii.edu/erddap/griddap/dhw_5km.csv"
ENDPOINTS = [
    (PACIOOS, "CRW_DHW"),
    (PACIOOS, "CRW_HOTSPOT"),
    (PACIOOS, "CRW_BAA"),
    (PACIOOS, "CRW_SSTANOMALY"),
    (PACIOOS, "CRW_SST"),
]
VARS = {v: ep for ep, v in ENDPOINTS}
UA = {"User-Agent": "CoralReefResearch/1.0 (academic; blue-coral-guardian archive extension)"}
BAA_LABEL = {0: "无热应激", 1: "关注", 2: "白化警告", 3: "警报一级", 4: "警报二级"}
LAT_STRIDE = 5   # 0.25°
LON_STRIDE = 5

REGIONS = {
    "xisha":  {"bbox": ("16.325", "111.825", "17.325", "112.925"),
               "label": "西沙·永乐/永兴群岛（含默认参考点 16.834,112.338）"},
    "beibu":  {"bbox": ("20.325", "109.325", "21.325", "110.825"),
               "label": "北部湾·涠洲岛/湛江外海"},
    # ---- 2026-12-04 南海全覆盖扩展 ----
    "xuande":   {"bbox": ("16.825", "112.325", "17.825", "113.325"),
                 "label": "西沙·宣德群岛/七连屿"},
    "langhua":  {"bbox": ("15.825", "112.325", "16.825", "113.325"),
                 "label": "西沙·浪花礁/玉琢礁"},
    "huangyan": {"bbox": ("15.025", "117.325", "16.025", "118.325"),
                 "label": "中沙·黄岩岛"},
    "dongsha":  {"bbox": ("20.325", "116.325", "21.325", "117.325"),
                 "label": "东沙群岛"},
    "meiji":    {"bbox": ("9.325", "115.325", "10.325", "116.325"),
                 "label": "南沙·美济礁/仁爱礁"},
    "yongshu":  {"bbox": ("9.325", "112.825", "10.325", "113.825"),
                 "label": "南沙·永暑礁/渚碧礁"},
    "lile":     {"bbox": ("10.325", "115.825", "11.325", "116.825"),
                 "label": "南沙·礼乐滩/海马滩"},
    "wana":     {"bbox": ("7.325", "111.325", "8.325", "112.325"),
                 "label": "南沙·万安滩/广雅滩"},
    "nansha_central": {"bbox": ("10.125", "113.825", "11.025", "115.325"),
                 "label": "南沙·礁区中枢（渚碧/赤瓜/东门，填补 113.8–115.3°E 空隙）"},
    "hainan":   {"bbox": ("18.025", "109.325", "19.025", "110.325"),
                 "label": "海南近岸·三亚/文昌"},
    # ---- 珊瑚三角区（全球生物多样性中心）----
    "palau":    {"bbox": ("6.825", "133.825", "7.825", "134.825"),
                 "label": "珊瑚三角区·帕劳"},
    "bunaken":  {"bbox": ("1.325", "124.325", "2.325", "125.325"),
                 "label": "珊瑚三角区·印尼美娜多/布纳肯"},
    "rajaampat": {"bbox": ("-0.675", "129.825", "0.325", "130.825"),
                  "label": "珊瑚三角区·印尼四王群岛"},
    "kimbe":    {"bbox": ("-5.675", "150.325", "-4.675", "151.325"),
                 "label": "珊瑚三角区·巴新金贝湾"},
    "solomon":  {"bbox": ("-9.675", "159.825", "-8.675", "160.825"),
                 "label": "珊瑚三角区·所罗门群岛"},
}


def build_url(var: str, a: str, b: str, bbox, tstride=1) -> str:
    s, w, n, e = bbox
    return (f"{VARS[var]}?{var}[({a}):{tstride}:({b})]"
            f"[({n}):{LAT_STRIDE}:({s})][({w}):{LON_STRIDE}:({e})]")


def fetch(var: str, a: str, b: str, bbox) -> str:
    for attempt in range(3):
        try:
            r = requests.get(build_url(var, a, b, bbox), headers=UA, timeout=120)
            if r.status_code == 200 and len(r.text) > 50:
                return r.text
        except Exception:
            pass
        time.sleep(8 * (attempt + 1))
    return ""


def spans_for_year(y: int, chunk_days: int = 90):
    d0, d1 = date(y, 1, 1), date(y, 12, 31)
    out, cur = [], d0
    while cur <= d1:
        nxt = min(cur + timedelta(days=chunk_days - 1), d1)
        out.append((cur.isoformat(), nxt.isoformat()))
        cur = nxt + timedelta(days=1)
    return out


def fetch_var_year(var: str, y: int, bbox) -> str:
    rows, head = [], None
    bb_tag = f"{bbox[0]}_{bbox[1]}"   # ⚠️ 缓存键必须含 bbox：不同区域同日期 chunk 不能互串
    for ca, cb in spans_for_year(y):
        cf = CHUNK / f".{var}_{y}_{ca}_{cb}_s5_{bb_tag}.csv"
        if cf.exists() and cf.stat().st_size > 200:
            txt = cf.read_text(encoding="utf-8", errors="replace")
        else:
            txt = fetch(var, ca, cb, bbox)
            if not txt:
                continue
            cf.write_text(txt, encoding="utf-8")
            time.sleep(0.6)
        lines = txt.splitlines()
        if head is None:
            head = lines[:2]
        rows.extend(lines[2:])
    return "\n".join((head or []) + rows) + "\n"


def read_cells(txt: str):
    out = {}
    r = csv.reader(_io.StringIO(txt))
    next(r, None)
    next(r, None)
    for row in r:
        if len(row) < 4:
            continue
        try:
            v = float(row[3])
            la, lo = float(row[1]), float(row[2])
        except ValueError:
            continue
        if math.isnan(v):
            continue
        out.setdefault(f"{la:.3f}_{lo:.3f}", []).append((row[0][:10], v))
    return out


def aggregate_year(y: int, bbox) -> dict:
    data = {}
    for var in ("CRW_DHW", "CRW_BAA", "CRW_HOTSPOT", "CRW_SSTANOMALY", "CRW_SST"):
        txt = fetch_var_year(var, y, bbox)
        data[var] = read_cells(txt)
    dhw = data.get("CRW_DHW") or {}
    if not dhw:
        return {}
    cells = {}
    for key, series in dhw.items():
        c = cells[key] = {"max": 0.0, "ge4": 0, "ge8": 0, "day": 0, "peak": ""}
        for d, v in series:
            if v > c["max"]:
                c["max"], c["peak"] = v, d
            if v >= 4.0:
                c["ge4"] += 1
            if v >= 8.0:
                c["ge8"] += 1
            c["day"] += 1
    baa = data.get("CRW_BAA") or {}
    for k, series in baa.items():
        if k not in cells:
            continue
        vals = [v for _, v in series]
        if vals:
            cells[k]["baaOfficial"] = int(round(max(vals)))
            cells[k]["baaDays"] = dict(sorted(Counter(int(round(v)) for v in vals).items()))
    for var, field in (("CRW_HOTSPOT", "hotspotMax"), ("CRW_SSTANOMALY", "sstAnomalyMax"),
                       ("CRW_SST", "sstMax")):
        for k, series in (data.get(var) or {}).items():
            if k in cells:
                vals = [v for _, v in series]
                if vals:
                    cells[k][field] = round(max(vals), 3)
    for k, series in (data.get("CRW_SST") or {}).items():
        if k in cells:
            vals = [v for _, v in series]
            if vals:
                cells[k]["sstMean"] = round(sum(vals) / len(vals), 3)
    for c in cells.values():
        c["baa"] = c.get("baaOfficial", 0 if c["max"] <= 0 else
                         (2 if c["max"] < 4 else (3 if c["max"] < 8 else 4)))
        c["baaLabel"] = BAA_LABEL.get(c["baa"], f"等级{c['baa']}")
        if "baaOfficial" not in c:
            c["baaEstimated"] = True
    return cells


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--region", required=True, choices=list(REGIONS))
    ap.add_argument("--start", type=int, default=1985)
    ap.add_argument("--end", type=int, default=date.today().year)
    args = ap.parse_args()
    bbox = REGIONS[args.region]["bbox"]
    print(f"[archive] {args.region} {REGIONS[args.region]['label']} "
          f"bbox={bbox} {args.start}-{args.end} 空间stride={LAT_STRIDE}", flush=True)

    idx = json.loads(INDEX.read_text(encoding="utf-8"))
    regions = idx.setdefault("regions", {})
    t0 = time.time()
    n_new = 0
    def _region_year_done(y: int) -> bool:
        """断点续跑：判断该区域该年是否已有格点。
        旧逻辑只用纬度前 5 位（如 '9.325'）匹配，会把同纬度的不同经度区域
        （如永暑 9.325–10.325N/112.8–113.8E 与美济 9.325–10.325N/115.3–116.3E）
        误判为已抓，导致永暑/北部湾永远跳过。改为经纬度双维精确匹配。"""
        cells = idx.get("years", {}).get(str(y))
        if not cells:
            return False
        s, w, n, e = (float(x) for x in bbox)
        for k in cells:
            try:
                la, lo = (float(x) for x in k.split("_"))
            except Exception:
                continue
            if s - 0.001 <= la <= n + 0.001 and w - 0.001 <= lo <= e + 0.001:
                return True
        return False

    for y in range(args.start, args.end + 1):
        if _region_year_done(y):
            continue  # 该区域该年已有数据，跳过（断点续跑）
        t1 = time.time()
        cells = aggregate_year(y, bbox)
        if not cells:
            print(f"  [warn] {y} 抓取失败，跳过", flush=True)
            continue
        cells["_meta"] = {"region": args.region, "bbox": list(bbox),
                          "spatialStride": LAT_STRIDE,
                          "source": "NOAA CRW v3.1 5km daily（0.25° 抽稀）"}
        # merge 而非覆盖：同一年字典里存多区域格点（key=纬度_经度，不冲突）
        idx.setdefault("years", {}).setdefault(str(y), {}).update(cells)
        regions.setdefault(args.region, {"label": REGIONS[args.region]["label"],
                                         "bbox": list(bbox)})
        # 增量落盘（每 5 年一次，防中断全丢）
        n_new += 1
        if n_new % 5 == 0:
            INDEX.write_text(json.dumps(idx, ensure_ascii=False), encoding="utf-8")
            _ok = notify_reload()
            print(f"  {y} 完成 格点={len(cells)} 累计{n_new}年 用时{time.time()-t0:.0f}s（已落盘{'，服务已热重载' if _ok else ''}）", flush=True)
        else:
            print(f"  {y} 完成 格点={len(cells)} 用时{time.time()-t1:.0f}s", flush=True)
    INDEX.write_text(json.dumps(idx, ensure_ascii=False), encoding="utf-8")
    _ok = notify_reload()
    print(f"[archive] 完成 新增 {n_new} 年 → {INDEX} 总用时 {time.time()-t0:.0f}s（服务热重载 {'OK' if _ok else '跳过'}）", flush=True)


if __name__ == "__main__":
    main()
