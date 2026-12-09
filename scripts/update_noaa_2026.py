#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""把 NOAA CRW 2026 年（1月1日 → 近实时）补进 data/noaa/climate_index.json。

口径与 climate_context.build_index 完全一致：
  · DHW: 逐年逐格点 max / ge4 天数 / ge8 天数 / 峰值日
  · BAA: 官方 CRW_BAA 产品最大等级（非阈值推算），含各等级天数
  · HotSpot / SSTANOMALY / SST 峰值
2026 为未完年（partial），注明截至日期。

用法：
    python scripts/update_noaa_2026.py --bbox 4.0,118.0,5.0,119.5
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import math
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import cache_noaa as cn  # noqa: E402

NOAA_DIR = ROOT / "data" / "noaa"
INDEX = NOAA_DIR / "climate_index.json"

BAA_LABEL = {0: "无热应激", 1: "关注", 2: "白化警告", 3: "警报一级", 4: "警报二级"}


def fetch_var_2026(var: str, bbox: tuple, end: str) -> str:
    """抓 2026-01-01 → end 的逐日数据（90 天分块 + 断点续传）。"""
    txt = cn.fetch_year(var, "2026-01-01", end, bbox, stride=1, chunk_days=90,
                        suffix="_2026")
    # 落盘成 build_index 同款原始文件名，便于以后全量重建
    raw = NOAA_DIR / f"_raw_CRW_{var}_2026.csv"
    raw.write_text(txt, encoding="utf-8")
    return txt


def read_cells(txt: str):
    """解析 ERDDAP CSV → {格点key: {var: [(time,val)...]}}（跳 NaN）。"""
    out: dict[str, list] = {}
    r = csv.reader(io.StringIO(txt))
    next(r)
    next(r)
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


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--bbox", default="4.0,118.0,5.0,119.5")
    ap.add_argument("--end", default="",
                    help="截止日期（默认 = 今天）")
    ap.add_argument("--vars", default="CRW_DHW,CRW_BAA,CRW_HOTSPOT,CRW_SSTANOMALY,CRW_SST")
    args = ap.parse_args()
    bbox = tuple(args.bbox.split(","))

    from datetime import date
    end = args.end or date.today().isoformat()

    idx = json.loads(INDEX.read_text(encoding="utf-8"))
    vars_want = [v.strip() for v in args.vars.split(",") if v.strip()]

    data: dict[str, dict] = {}
    for var in vars_want:
        t0 = time.time()
        print(f"[抓取] {var} 2026-01-01 → {end} …", flush=True)
        txt = fetch_var_2026(var, bbox, end)
        data[var] = read_cells(txt)
        print(f"  {var}: {sum(len(v) for v in data[var].values())} 个观测, "
              f"{len(data[var])} 格点, {time.time()-t0:.0f}s", flush=True)

    dhw_cells = data.get("CRW_DHW") or {}
    if not dhw_cells:
        raise SystemExit("CRW_DHW 抓取失败，不写入索引")

    cells: dict[str, dict] = {}
    for key, series in dhw_cells.items():
        c = cells[key] = {"max": 0.0, "ge4": 0, "ge8": 0, "day": 0, "peak": ""}
        for d, v in series:
            if v > c["max"]:
                c["max"] = v
                c["peak"] = d
            if v >= 4.0:
                c["ge4"] += 1
            if v >= 8.0:
                c["ge8"] += 1
            c["day"] += 1

    keys = set(cells)
    baa = data.get("CRW_BAA") or {}
    if baa:
        from collections import Counter
        for k, series in baa.items():
            if k not in keys:
                continue
            vals = [v for _, v in series]
            if vals:
                cells[k]["baaOfficial"] = int(round(max(vals)))
                cells[k]["baaDays"] = dict(sorted(Counter(int(round(v)) for v in vals).items()))
    for var, field in (("CRW_HOTSPOT", "hotspotMax"),
                       ("CRW_SSTANOMALY", "sstAnomalyMax"),
                       ("CRW_SST", "sstMax")):
        for k, series in (data.get(var) or {}).items():
            if k not in keys:
                continue
            vals = [v for _, v in series]
            if vals:
                cells[k][field] = round(max(vals), 3)
    for k, series in (data.get("CRW_SST") or {}).items():
        if k not in keys:
            continue
        vals = [v for _, v in series]
        if vals:
            cells[k]["sstMean"] = round(sum(vals) / len(vals), 3)

    for c in cells.values():
        if "baaOfficial" in c:
            b = c["baaOfficial"]
        else:
            m = c["max"]
            b = 0 if m <= 0 else (2 if m < 4 else (3 if m < 8 else 4))
            c["baaEstimated"] = True
        c["baa"] = b
        c["baaLabel"] = BAA_LABEL.get(b, f"等级{b}")

    entry = {k: cells[k] for k in sorted(cells)}
    entry["_meta"] = {
        "partial": True,
        "through": end,
        "note": f"2026 年为进行中年份，数据截至 {end}（NOAA CRW 近实时）",
    }
    idx["years"]["2026"] = entry
    INDEX.write_text(json.dumps(idx, ensure_ascii=False), encoding="utf-8")
    mx = max(c["max"] for c in cells.values())
    n_off = sum(1 for c in cells.values() if "baaOfficial" in c)
    print(f"[完成] 2026 条目已并入索引：{len(cells)} 格点, 峰值 DHW={mx:.2f}, "
          f"官方 BAA 覆盖 {n_off} 格点 → {INDEX}")


if __name__ == "__main__":
    main()
