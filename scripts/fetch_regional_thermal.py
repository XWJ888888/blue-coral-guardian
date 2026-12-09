#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
fetch_regional_thermal.py —— 区域热压力历史序列（南海 + 珊瑚金三角 + 印太对照）
================================================================================
两条数据通道，能拿到官方产品就用官方，拿不到就用卫星再分析 SST 按标准公式重算，
并**在数据里标明来源与算法**，绝不把估算值冒充成 NOAA 官方 DHW：

  通道 A（首选）NOAA CRW 5km ERDDAP：直接取 CRW_DHW / CRW_BAA 日值。
  通道 B（回退）卫星/再分析融合日尺度 SST（Open-Meteo Marine，2022-11 至今）：
        · 用基准期（1991–2020）各月气候态均值求 MMM（最大月均温）
        · 逐日 HotSpot = SST − MMM（负值记 0）
        · DHW = 近 84 天 HotSpot 之和 ÷ 7（°C-weeks，与 CRW 定义一致）
        · BAA 由 DHW 换算（watch/warning/alert1/alert2/alert3）

产物：`data/noaa_regions/{site}.json`（逐年聚合）+ `index.json`（服务端秒查）
年表字段：dhwMax/dhwMean/daysDhw4/daysDhw8/baaMax/peakMonth/hotMonths/
          coverageDays/sstMax/hotspotMax/dhwMethod/source

用法：
    python scripts/fetch_regional_thermal.py --since 1985 --workers 4
    python scripts/fetch_regional_thermal.py --sites scs_xisha_yongxing --since 2010 --force-source openmeteo
    python scripts/fetch_regional_thermal.py --report
"""
from __future__ import annotations

import argparse
import json
import math
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import reef_regions as RR

try:
    import requests
except ImportError:
    requests = None

DATA = RR.DATA
INDEX = RR.INDEX
NOAA_BASE = "https://coastwatch.pfeg.noaa.gov/erddap/griddap/NOAA_DHW.csv"
OM_BASE = "https://marine-api.open-meteo.com/v1/marine"   # 卫星/再分析融合海表温度（2022-11 起）
_print_lock = threading.Lock()


def log(*a):
    with _print_lock:
        print(*a, flush=True)


# ---------------------------------------------------------------- 通道 A：NOAA CRW
def _noaa_url(var: str, d0: str, d1: str, lat: float, lon: float) -> str:
    return f"{NOAA_BASE}?{var}%5B({d0}):1:({d1})%5D%5B({lat})%5D%5B({lon})%5D"


def _parse_erddap_csv(text: str) -> dict[str, float]:
    out: dict[str, float] = {}
    if "time," not in text[:200]:
        return out
    for ln in text.splitlines()[2:]:
        p = ln.split(",")
        if len(p) < 4:
            continue
        try:
            v = float(p[3])
        except ValueError:
            continue
        if v != v or abs(v) > 1e4:
            continue
        out[p[0][:10]] = v
    return out


def try_noaa(sess, site: dict, d0: str, d1: str, timeout: float = 90) -> tuple[dict, dict] | None:
    dhw = baa = None
    for var in ("CRW_DHW", "CRW_BAA"):
        for attempt in range(2):
            try:
                r = sess.get(_noaa_url(var, d0, d1, site["lat"], site["lon"]), timeout=timeout)
                if r.status_code == 200:
                    vals = _parse_erddap_csv(r.text)
                    if var == "CRW_DHW":
                        dhw = vals
                    else:
                        baa = vals
                    break
                if r.status_code in (404, 503):
                    return None
                time.sleep(1.5)
            except Exception:
                time.sleep(1.5)
    if not dhw:
        return None
    return dhw, (baa or {})


# ---------------------------------------------------------------- 通道 B：SST 再分析
def fetch_openmeteo(sess, site: dict, d0: str, d1: str) -> dict[str, float] | None:
    u = (f"{OM_BASE}?latitude={site['lat']}&longitude={site['lon']}"
         f"&daily=sea_surface_temperature_mean,sea_surface_temperature_max"
         f"&start_date={d0}&end_date={d1}&timezone=GMT")
    for attempt in range(3):
        try:
            r = sess.get(u, timeout=120)
            if r.status_code == 200:
                d = r.json().get("daily", {})
                times = d.get("time", [])
                mean = d.get("sea_surface_temperature_mean", [])
                mx = d.get("sea_surface_temperature_max", [])
                out = {}
                for i, t in enumerate(times):
                    v = mean[i] if i < len(mean) else None
                    if v is None:
                        continue
                    out[t] = {"mean": float(v), "max": float(mx[i]) if i < len(mx) and mx[i] is not None else None}
                return out
            time.sleep(2 + attempt * 3)
        except Exception:
            time.sleep(2 + attempt * 3)
    return None


def dhw_from_sst(daily: dict[str, dict], baseline: tuple[int, int] = (1991, 2020)) -> dict[str, dict]:
    """按 CRW 定义由日 SST 重算 DHW / HotSpot。"""
    days = sorted(daily)
    if not days:
        return {}
    # 月度气候态（基准期优先，样本不足退回全期）
    def month_clim(y0, y1):
        acc: dict[int, list[float]] = {m: [] for m in range(1, 13)}
        for d in days:
            y, m = int(d[:4]), int(d[5:7])
            if y0 <= y <= y1:
                acc[m].append(daily[d]["mean"])
        return {m: (sum(v) / len(v) if v else None) for m, v in acc.items()}

    clim = month_clim(*baseline)
    if sum(1 for v in clim.values() if v) < 6:
        clim = month_clim(1900, 2100)
    mmm = max([v for v in clim.values() if v is not None], default=None)
    if mmm is None:
        return {}

    out = {}
    window: list[float] = []
    for d in days:
        sst = daily[d]["mean"]
        hs = max(sst - mmm, 0.0)
        window.append(hs)
        if len(window) > 84:
            window.pop(0)
        dhw = sum(window) / 7.0
        out[d] = {"dhw": round(dhw, 2), "hotspot": round(hs, 2),
                  "sst": round(sst, 2), "sstMax": daily[d].get("max")}
    for d in out:
        out[d]["mmm"] = round(mmm, 2)
    return out


def baa_from_dhw(dhw: float) -> int:
    if dhw >= 12:
        return 5
    if dhw >= 8:
        return 4
    if dhw >= 4:
        return 3
    if dhw >= 1:
        return 2
    if dhw > 0:
        return 1
    return 0


# ---------------------------------------------------------------- 聚合
def aggregate(daily: dict[str, dict], method: str, source: str) -> dict[str, dict]:
    years: dict[str, dict] = {}
    for d, v in sorted(daily.items()):
        y = d[:4]
        yrec = years.setdefault(y, {"dhwMax": 0.0, "dhwSum": 0.0, "daysDhw4": 0, "daysDhw8": 0,
                                    "baaMax": 0, "coverageDays": 0, "hotDays": [],
                                    "sstMax": None, "hotspotMax": 0.0, "peakMonth": None})
        yrec["coverageDays"] += 1
        dhw = float(v.get("dhw") or 0)
        yrec["dhwSum"] += dhw
        if dhw > yrec["dhwMax"]:
            yrec["dhwMax"] = dhw
            yrec["peakMonth"] = int(d[5:7])
        if dhw >= 4:
            yrec["daysDhw4"] += 1
            yrec["hotDays"].append(d)
        if dhw >= 8:
            yrec["daysDhw8"] += 1
        yrec["baaMax"] = max(yrec["baaMax"], int(v.get("baa", baa_from_dhw(dhw))))
        hs = float(v.get("hotspot") or 0)
        yrec["hotspotMax"] = max(yrec["hotspotMax"], hs)
        sm = v.get("sstMax") or v.get("sst")
        if sm is not None:
            yrec["sstMax"] = max(yrec["sstMax"] or -99, float(sm))
    for y, r in years.items():
        hot_months = sorted({int(d[5:7]) for d in r.pop("hotDays")})
        cov = r["coverageDays"]
        years[y] = {
            "dhwMax": round(r["dhwMax"], 2),
            "dhwMean": round(r["dhwSum"] / cov, 3) if cov else None,
            "daysDhw4": r["daysDhw4"], "daysDhw8": r["daysDhw8"],
            "baaMax": r["baaMax"], "peakMonth": r["peakMonth"],
            "hotMonths": hot_months, "coverageDays": cov,
            "sstMax": round(r["sstMax"], 2) if r["sstMax"] else None,
            "hotspotMax": round(r["hotspotMax"], 2),
            "dhwMethod": method, "source": source,
        }
    return years


def fetch_site(site: dict, since: int, until: int, force_source: str = "",
               workers_note: str = "") -> dict:
    f = DATA / f"{site['id']}.json"
    cache = {}
    if f.exists():
        try:
            cache = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            cache = {}
    years = cache.get("years", {})
    have = [int(y) for y in years]
    d0 = f"{since}-01-01"
    d1 = f"{min(until, date.today().year)}-{date.today().strftime('%m-%d')}"
    need = (not years) or (min(have) > since) or (max(have) < until)

    sess = requests.Session()
    src, method = "NOAA CRW 5km", "官方 CRW_DHW"
    new_years: dict[str, dict] = {}
    if force_source != "openmeteo":
        got = try_noaa(sess, site, max(d0, "1985-04-02"), d1)
        if got:
            dhw, baa = got
            daily = {}
            for d, v in dhw.items():
                rec = {"dhw": v, "hotspot": None, "baa": baa.get(d)}
                if d in baa:
                    rec["baa"] = baa[d]
                daily[d] = rec
            new_years = aggregate(daily, "官方 CRW_DHW", src)
    if not new_years:
        sst = fetch_openmeteo(sess, site, d0, d1)
        if sst:
            daily = dhw_from_sst(sst)
            src, method = "卫星再分析日 SST（Open-Meteo Marine，2022-11 起，MMM 按全期气候态）", "SST→DHW 重算"
            new_years = aggregate(daily, method, src)

    if new_years:
        # 只覆盖本次重新计算的年份，保留既有其它年份
        years.update(new_years)
        DATA.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps({
            "siteId": site["id"], "nameCn": site["nameCn"], "lat": site["lat"], "lon": site["lon"],
            "region": site["region"], "source": src, "dhwMethod": method,
            "updatedAt": datetime.now().isoformat(timespec="seconds"), "years": years,
        }, ensure_ascii=False), encoding="utf-8")
    return {"siteId": site["id"], "years": years, "source": src, "new": len(new_years)}


def rebuild_index() -> dict:
    idx = {"source": "NOAA CRW 5km / Open-Meteo Marine SST",
           "builtAt": datetime.now().isoformat(timespec="seconds"), "sites": {}}
    if DATA.exists():
        for f in sorted(DATA.glob("*.json")):
            if f.name == "index.json":
                continue
            try:
                d = json.loads(f.read_text(encoding="utf-8"))
            except Exception:
                continue
            if d.get("siteId") and d.get("years"):
                idx["sites"][d["siteId"]] = d
    DATA.mkdir(parents=True, exist_ok=True)
    INDEX.write_text(json.dumps(idx, ensure_ascii=False), encoding="utf-8")
    return idx


def report():
    idx = rebuild_index()
    sites = idx.get("sites", {})
    print(f"点位总数 {len(RR.SITES)}；已有序列 {len(sites)}")
    yy = set()
    for sid, d in sorted(sites.items()):
        ys = sorted(int(y) for y in d["years"])
        yy.update(ys)
        s = RR.SITE_BY_ID.get(sid, {})
        print(f"  {s.get('nameCn', sid):<24}{s.get('region', ''):<10}"
              f"{min(ys) if ys else '-'}~{max(ys) if ys else '-'} 年数={len(ys):<3} {d.get('dhwMethod', '')}")
    if yy:
        print(f"年份覆盖 {min(yy)}~{max(yy)}")
    return idx


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--since", type=int, default=1985)
    ap.add_argument("--until", type=int, default=date.today().year)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--sites", default="")
    ap.add_argument("--region", default="")
    ap.add_argument("--force-source", default="", choices=["", "noaa", "openmeteo"])
    ap.add_argument("--report", action="store_true")
    args = ap.parse_args()

    if args.report:
        report()
        return
    if requests is None:
        sys.exit("需要 requests")

    sites = RR.SITES
    if args.sites:
        want = {s.strip() for s in args.sites.split(",") if s.strip()}
        sites = [s for s in sites if s["id"] in want]
    if args.region:
        sites = [s for s in sites if s["region"] == args.region]
    if not sites:
        sys.exit("没有匹配点位")

    DATA.mkdir(parents=True, exist_ok=True)
    t0, done = time.time(), 0
    with ThreadPoolExecutor(max_workers=args.workers) as ex:
        futs = {ex.submit(fetch_site, s, args.since, args.until, args.force_source): s for s in sites}
        for fu in as_completed(futs):
            s = futs[fu]
            done += 1
            try:
                r = fu.result()
                log(f"[{done}/{len(sites)}] {s['nameCn']}: {len(r['years'])} 年，源={r['source'][:28]}")
            except Exception as e:
                log(f"[{done}/{len(sites)}] {s['nameCn']} 失败 {type(e).__name__}: {e}")
    idx = rebuild_index()
    log(f"完成 {len(idx['sites'])} 点位 → {INDEX}；用时 {round(time.time()-t0)}s")


if __name__ == "__main__":
    main()
