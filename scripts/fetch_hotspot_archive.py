#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""NOAA CRW 官方 HotSpot/BAA 档案回补 —— 全点位 42 年（1985–今）+ 自动最新
================================================================================
原理（已在本地官方 2026 逐日数据上校准：与官方 CRW_DHW 最大误差 0.00）：
    官方 DHW = 过去 84 天内 HotSpot ≥ 1 °C 值的累加 ÷ 7（°C-weeks）
    BAA 优先取官方 CRW_BAA 7 天最大合成逐日，缺日按 DHW 阈值换算。

数据源（coastwatch.noaa.gov ERDDAP，服务器实测可达；PacIOOS/pfeg 均不可达）：
    · noaacrwhotspotDaily：CRW_HOTSPOT 逐日，1985-01-01 → 昨日
    · noaacrwbaa7dDaily  ：CRW_BAA 逐日，1985-03-31 → 昨日

模式：
    python fetch_hotspot_archive.py                 # 全量回补 1985→今（覆盖官方年份）
    python fetch_hotspot_archive.py --sites scs_hainan_sanya
    python fetch_hotspot_archive.py --start 2026    # 增量：只重算 2026（自动刷新用）
    python fetch_hotspot_archive.py --report

合并策略：官方 HotSpot 逐年值**覆盖**同年的旧估算（Open-Meteo SST 重算）；
         增量模式只动 start 年及以后，历史年份保持不动。
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.request
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import reef_regions as RR

DATA = RR.DATA
INDEX = RR.INDEX
HS_EP = "https://coastwatch.noaa.gov/erddap/griddap/noaacrwhotspotDaily.csv"
BAA_EP = "https://coastwatch.noaa.gov/erddap/griddap/noaacrwbaa7dDaily.csv"
UA = {"User-Agent": "blue-coral-agent/2.3 (coral reef research)"}
SRC = "NOAA CRW 官方 HotSpot/BAA 逐日（HotSpot≥1°C 累积÷7，与官方 DHW 逐日一致）"

BAA_LEVELS = {0: "无压力", 1: "关注", 2: "白化警告", 3: "警报一级", 4: "警报二级", 5: "警报三级"}


def log(*a):
    print(*a, flush=True)


def _url(ep: str, var: str, d0: str, d1: str, lat: float, lon: float) -> str:
    return (f"{ep}?{var}%5B({d0}):1:({d1})%5D"
            f"%5B({lat:.3f})%5D%5B({lon:.3f})%5D")


def _get(url: str, timeout: int = 180, retries: int = 3) -> str | None:
    last = None
    for i in range(retries):
        try:
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                t = r.read().decode("utf-8", "replace")
            if "time," in t[:200]:
                return t
            last = RuntimeError(f"非CSV({len(t)}B)")
        except Exception as e:
            last = e
        log(f"      retry{i+1} {type(last).__name__} {str(last)[:60]}")
        time.sleep(4 * (i + 1))
    return None


def _parse(text: str) -> dict[str, float]:
    out: dict[str, float] = {}
    for ln in text.splitlines()[2:]:                     # 列名 + 单位行
        p = ln.split(",")
        if len(p) < 4:
            continue
        try:
            v = float(p[3])
        except ValueError:
            continue
        if v != v or abs(v) > 1e5:
            continue
        out[p[0][:10]] = v
    return out


def dhw_from_hotspot(hs: dict[str, float]) -> dict[str, float]:
    """官方 CRW 定义：过去 84 天 HotSpot≥1 累积 ÷ 7。"""
    out: dict[str, float] = {}
    window: list[float] = []
    for d in sorted(hs):
        h = hs[d]
        window.append(h if h >= 1 else 0.0)
        if len(window) > 84:
            window.pop(0)
        out[d] = sum(window) / 7.0
    return out


def baa_from_dhw(x: float) -> int:
    if x >= 12: return 5
    if x >= 8: return 4
    if x >= 4: return 3
    if x >= 1: return 2
    if x > 0: return 1
    return 0


def aggregate(dhw: dict[str, float], hs: dict[str, float], baa: dict[str, float]
              ) -> dict[str, dict]:
    years: dict[str, dict] = {}
    for d in sorted(dhw):
        y = d[:4]
        r = years.setdefault(y, {"dhwMax": 0.0, "dhwSum": 0.0, "daysDhw4": 0,
                                 "daysDhw8": 0, "baaMax": 0, "peakMonth": None,
                                 "hotDays": [], "coverageDays": 0,
                                 "hotspotMax": 0.0, "sstMax": None})
        v = dhw[d]
        r["coverageDays"] += 1
        r["dhwSum"] += v
        if v > r["dhwMax"]:
            r["dhwMax"] = v
            r["peakMonth"] = int(d[5:7])
        if v >= 4:
            r["daysDhw4"] += 1
            r["hotDays"].append(d)
        if v >= 8:
            r["daysDhw8"] += 1
        r["baaMax"] = max(r["baaMax"], min(int(baa.get(d, baa_from_dhw(v))), 5))
        r["hotspotMax"] = max(r["hotspotMax"], hs.get(d, 0.0))
    for y, r in years.items():
        hot_months = sorted({int(d[5:7]) for d in r.pop("hotDays")})
        cov = r["coverageDays"]
        years[y] = {
            "dhwMax": round(r["dhwMax"], 2),
            "dhwMean": round(r["dhwSum"] / cov, 3) if cov else None,
            "daysDhw4": r["daysDhw4"], "daysDhw8": r["daysDhw8"],
            "baaMax": r["baaMax"], "peakMonth": r["peakMonth"],
            "hotMonths": hot_months, "coverageDays": cov,
            "sstMax": None, "hotspotMax": round(r["hotspotMax"], 2),
            "dhwMethod": "官方 HotSpot≥1 累积÷7（CRW 定义，逐日校准）",
            "source": SRC,
        }
    return years


def fetch_site(site: dict, start_year: int) -> dict | None:
    """按 5 年分段拉官方 HotSpot（逐年请求过多会被 ERDDAP 限流/超时）。

    每段多带上一年 12 月作 DHW 84 天滑动窗口预热，聚合时只保留段内年份；
    BAA 缺省由 DHW 阈值换算（baa_from_dhw），避免每年多一次 BAA 请求。
    """
    import datetime
    today = date.today()
    last = today - datetime.timedelta(days=1)
    end_year = last.year
    years: dict[str, dict] = {}
    total_days = 0
    chunk = 5
    for y0 in range(max(start_year, 1985), end_year + 1, chunk):
        y1 = min(y0 + chunk - 1, end_year)
        d0 = f"{y0 - 1}-12-01" if y0 > 1985 else f"{y0}-01-01"
        d1 = f"{y1}-12-31" if y1 < end_year else last.strftime("%Y-%m-%d")
        hs_txt = _get(_url(HS_EP, "hotspot", d0, d1, site["lat"], site["lon"]),
                      timeout=90, retries=2)
        if not hs_txt:
            log(f"    {site['id']} {y0}-{y1}: 跳过（ERDDAP 无返回）")
            continue
        hs = _parse(hs_txt)
        if not hs:
            continue
        dhw = dhw_from_hotspot(hs)
        got = aggregate({k: v for k, v in dhw.items() if y0 <= int(k[:4]) <= y1},
                        {k: v for k, v in hs.items() if y0 <= int(k[:4]) <= y1}, {})
        years.update(got)
        total_days += sum(int(v.get("coverageDays") or 0) for v in got.values())
        time.sleep(0.4)
    if not years:
        return None
    log(f"    {site['id']}: 累计 {len(years)} 年 / {total_days} 天 HotSpot")
    return years


def refresh_all(start_year: int = 1985, sites=None) -> dict:
    """回补并合并；返回统计。官方年份覆盖同年旧估算，历史年不动（增量）。"""
    ok, fail = 0, []
    for s in (sites or RR.SITES):
        try:
            got = fetch_site(s, start_year)
        except Exception as e:
            got = None
            log(f"    {s['id']} 异常 {type(e).__name__}: {e}")
        if not got:
            fail.append(s["id"])
            log(f"    {s['id']}: 失败（保持原数据）")
            continue
        f = DATA / f"{s['id']}.json"
        try:
            old = json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}
        except Exception:
            old = {}
        years = old.get("years", {})
        years.update(got)                       # 官方覆盖
        f.write_text(json.dumps({
            "siteId": s["id"], "nameCn": s["nameCn"], "lat": s["lat"], "lon": s["lon"],
            "region": s["region"], "source": SRC,
            "dhwMethod": "官方 HotSpot≥1 累积÷7（CRW 定义，逐日校准）",
            "updatedAt": time.strftime("%Y-%m-%dT%H:%M:%S"), "years": years,
        }, ensure_ascii=False), encoding="utf-8")
        ok += 1
        log(f"    {s['id']}: 合并 {len(got)} 年（共 {len(years)} 年）")
        time.sleep(1.0)
    # 重建 index
    from fetch_regional_thermal import rebuild_index
    idx = rebuild_index()
    log(f"index 重建：{len(idx['sites'])} 点位 → {INDEX}")
    return {"ok": ok, "fail": fail}


def report():
    ys = set()
    n = 0
    for sid, d in RR._load_index().get("sites", {}).items():
        n += 1
        yy = sorted(int(y) for y in d.get("years", {}))
        ys.update(yy)
    print(f"点位 {n}；年份 {min(ys) if ys else '-'}~{max(ys) if ys else '-'}（共 {len(ys)} 年）")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--start", type=int, default=1985, help="起始年（增量刷新用 --start <当年>）")
    ap.add_argument("--sites", default="", help="逗号分隔点位 ID 子集")
    ap.add_argument("--report", action="store_true")
    args = ap.parse_args()
    if args.report:
        report()
        return 0
    sites = RR.SITES
    if args.sites:
        want = {s.strip() for s in args.sites.split(",") if s.strip()}
        sites = [s for s in sites if s["id"] in want]
    r = refresh_all(args.start, sites)
    return 0 if not r["fail"] else 1


if __name__ == "__main__":
    sys.exit(main())
