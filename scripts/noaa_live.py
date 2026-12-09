#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
noaa_live.py —— NOAA 珊瑚白化热应激「实时查询」模块（任意经纬度）
====================================================================
与 climate_context.py / reef_regions.py 的区别
------------------------------------------------
* climate_context.py：只读本地仙本那 0.1°×0.1° 缓存，网格外一律 ok=False。
* reef_regions.py：读 39 个预置点位缓存，>150km 不出结论。
* **本模块：用户传入任意经纬度，实时拉取全球 5km 产品，一次请求覆盖多年。**

双通道（官方优先，拿不到用卫星再分析 SST 按 CRW 定义重算，绝不冒充官方）：
  A  NOAA CRW 5km ERDDAP：CRW_DHW（°C-weeks）+ CRW_BAA（官方预警等级）日值。
  B  Open-Meteo Marine 日 SST：HotSpot=SST−MMM，DHW=84d 累积÷7（CRW 口径）。
带磁盘缓存（data/noaa_live/，默认 12h 有效）。NOAA 快速探活（默认 8s），
不通立即降级，避免识别接口被网络拖死。

对外：`context_for(lat, lon, year=None, refresh=False)`，
返回结构与 climate_context.context_for() 兼容，调用方无需改判据。

CLI:
  python noaa_live.py --lat 16.834 --lon 112.338 --year 2026
  python noaa_live.py --lat 4.4 --lon 118.8 --refresh
"""
from __future__ import annotations

import argparse
import json
import time
from collections import defaultdict
from datetime import date
from pathlib import Path
from typing import Any

try:
    import requests
except ImportError:                                    # pragma: no cover
    requests = None

ROOT = Path(__file__).resolve().parent.parent
CACHE_DIR = ROOT / "data" / "noaa_live"
CACHE_TTL_HOURS = 12
NOAA_PROBE_TIMEOUT = 20.0        # NOAA 官方探活超时（快速失败）
NOAA_FETCH_TIMEOUT = 25.0
NOAA_COOLDOWN_SEC = 1800        # 探活失败后 30min 内不再重试（熔断）
OM_FETCH_TIMEOUT = 45.0
LOOKBACK_YEARS = 42             # 一次请求覆盖完整 NOAA CRW 档案（1985→当年，共 42 年）；缓存复用，非每次全量重拉
_noaa_down_until = 0.0          # 模块级熔断时间戳

NOAA_BASE = "https://pae-paha.pacioos.hawaii.edu/erddap/griddap/dhw_5km.csv"  # 2026-12-04: pfeg 黑名单 403 → PacIOOS 镜像（与档案构建同源）
OM_BASE = "https://marine-api.open-meteo.com/v1/marine"

BAA_LABEL = {
    0: "无压力", 1: "白化观察", 2: "白化警告",
    3: "白化警报一级", 4: "白化警报二级", 5: "白化警报三级",
}
BAA_RISK = {0: 0.0, 1: 0.25, 2: 0.5, 3: 0.75, 4: 1.0, 5: 1.0}
DHW_THRESHOLDS = [
    (8.0, "严重热应激：大面积白化并可能出现死亡"),
    (4.0, "中度热应激：已具备明显白化条件"),
    (1.0, "轻度热应激：需持续关注"),
    (0.0, "无明显热应激"),
]


def dhw_verdict(dhw_max: float) -> str:
    for th, desc in DHW_THRESHOLDS:
        if dhw_max >= th:
            return desc
    return DHW_THRESHOLDS[-1][1]


def baa_from_dhw(dhw: float) -> int:
    if dhw >= 8:
        return 4
    if dhw >= 4:
        return 3
    if dhw >= 2:
        return 2
    if dhw >= 1:
        return 1
    return 0


def _noaa_url(var: str, d0: str, d1: str, lat: float, lon: float) -> str:
    return (f"{NOAA_BASE}?{var}%5B({d0}):1:({d1})%5D"
            f"%5B({lat:.3f})%5D%5B({lon:.3f})%5D")


def _parse_erddap_csv(text: str, col: int = 3) -> dict[str, float]:
    out: dict[str, float] = {}
    lines = text.splitlines()
    if not lines or "time" not in lines[0][:160]:
        return out
    for ln in lines[2:]:                 # 表头 + 单位行
        p = ln.split(",")
        if len(p) <= col:
            continue
        try:
            v = float(p[col])
        except ValueError:
            continue
        if v != v or abs(v) > 1e5:
            continue
        out[p[0][:10]] = v
    return out


def _series_to_years(series: dict[str, float]) -> dict[int, list[tuple[str, float]]]:
    y: dict[int, list[tuple[str, float]]] = defaultdict(list)
    for d, v in series.items():
        y[int(d[:4])].append((d, v))
    for k in y:
        y[k].sort()
    return dict(y)


def _aggregate_year(dhw_vals: list[tuple[str, float]],
                    baa_vals: list[tuple[str, float]] | None,
                    hotspot_vals: list[tuple[str, float]] | None = None,
                    sst_vals: list[tuple[str, float]] | None = None,
                    official_baa: bool = True) -> dict[str, Any] | None:
    if not dhw_vals:
        return None
    dhw_max = max(v for _, v in dhw_vals)
    peak_date = next(d for d, v in dhw_vals if v == dhw_max)
    baa_max = None
    if baa_vals:
        nums = [int(v) for _, v in baa_vals if v == v]
        if nums:
            baa_max = max(nums)
    if baa_max is None:
        baa_max = baa_from_dhw(dhw_max)
        official_baa = False
    baa_max = min(int(baa_max), 5)
    return {
        "dhwMax": round(dhw_max, 2),
        "daysDhwGe4": sum(1 for _, v in dhw_vals if v >= 4),
        "daysDhwGe8": sum(1 for _, v in dhw_vals if v >= 8),
        "peakDate": peak_date,
        "baa": baa_max,
        "baaLabel": BAA_LABEL.get(baa_max, BAA_LABEL[4]),
        "baaSource": "NOAA 官方 CRW_BAA 产品" if official_baa else "按 DHW 阈值换算（非官方产品）",
        "hotspotMax": round(max((v for _, v in hotspot_vals), default=0.0), 2) if hotspot_vals else None,
        "sstMax": round(max((v for _, v in sst_vals), default=0.0), 2) if sst_vals else None,
        "coverageDays": len(dhw_vals),
    }


def _dhw_from_sst(daily: dict[str, dict], baseline: tuple[int, int] = (1991, 2020)
                  ) -> dict[str, dict]:
    days = sorted(daily)
    if len(days) < 30:
        return {}

    def month_clim(y0: int, y1: int):
        acc: dict[int, list[float]] = {m: [] for m in range(1, 13)}
        for d in days:
            y, m = int(d[:4]), int(d[5:7])
            if y0 <= y <= y1:
                acc[m].append(daily[d]["mean"])
        return {m: (sum(v) / len(v) if v else None) for m, v in acc.items()}

    clim = month_clim(*baseline)
    if sum(1 for v in clim.values() if v is not None) < 6:
        clim = month_clim(1900, 2100)
    mmm = max([v for v in clim.values() if v is not None], default=None)
    if mmm is None:
        return {}
    out: dict[str, dict] = {}
    window: list[float] = []
    for d in days:
        sst = daily[d]["mean"]
        hs = max(sst - mmm, 0.0)
        window.append(hs)
        if len(window) > 84:
            window.pop(0)
        out[d] = {"dhw": round(sum(window) / 7.0, 2), "hotspot": round(hs, 2), "sst": round(sst, 2)}
    return out


# ------------------------------------------------------------------ 数据拉取
def _fetch_all(lat: float, lon: float, d0: str, d1: str) -> tuple[dict[int, dict], str, dict[str, float]]:
    """一次请求取回整段序列，按年聚合。返回 (years_map, 来源说明, 逐日DHW字典)。"""
    global _noaa_down_until
    years: dict[int, dict] = {}
    sess = requests.Session() if requests else None
    if not sess:
        return years, "", {}

    # ---- 通道 A：NOAA 官方（快速探活，不通立即降级；失败后熔断 30min）----
    if time.time() >= _noaa_down_until:
        try:
            dhw = baa = None
            r = sess.get(_noaa_url("CRW_DHW", d0, d1, lat, lon),
                         timeout=NOAA_PROBE_TIMEOUT,
                         headers={"User-Agent": "blue-coral-agent/2.3"})
            if r.status_code == 200:
                dhw = _parse_erddap_csv(r.text)
            if dhw:
                try:
                    rb = sess.get(_noaa_url("CRW_BAA", d0, d1, lat, lon),
                                  timeout=NOAA_FETCH_TIMEOUT,
                                  headers={"User-Agent": "blue-coral-agent/2.3"})
                    if rb.status_code == 200:
                        baa = _parse_erddap_csv(rb.text)
                except Exception:
                    baa = None
                dy, by = _series_to_years(dhw), _series_to_years(baa or {})
                for y in dy:
                    agg = _aggregate_year(dy[y], by.get(y),
                                          official_baa=bool(baa and y in by))
                    if agg:
                        years[y] = agg
                if years:
                    _noaa_down_until = 0.0
                    daily_dhw = {d: float(v) for d, v in dhw.items() if v == v}
                    return years, "NOAA CRW 5km 官方产品（ERDDAP 实时）", daily_dhw
            else:
                _noaa_down_until = time.time() + NOAA_COOLDOWN_SEC
        except Exception:
            _noaa_down_until = time.time() + NOAA_COOLDOWN_SEC

    # ---- 通道 B：Open-Meteo SST 按 CRW 定义重算 ----
    u = (f"{OM_BASE}?latitude={lat}&longitude={lon}"
         f"&daily=sea_surface_temperature_mean,sea_surface_temperature_max"
         f"&start_date={d0}&end_date={d1}&timezone=GMT")
    daily: dict[str, dict] = {}
    for attempt in range(2):
        try:
            r = sess.get(u, timeout=OM_FETCH_TIMEOUT,
                         headers={"User-Agent": "blue-coral-agent/2.3"})
            if r.status_code == 200:
                d = r.json().get("daily", {})
                times = d.get("time", [])
                mean = d.get("sea_surface_temperature_mean", [])
                mx = d.get("sea_surface_temperature_max", [])
                for i, t in enumerate(times):
                    if i < len(mean) and mean[i] is not None:
                        daily[t] = {"mean": float(mean[i]),
                                    "max": float(mx[i]) if i < len(mx) and mx[i] is not None else None}
                if daily:
                    break
        except Exception:
            time.sleep(1.5 + attempt * 2)
    if not daily:
        return years, "", {}
    calc = _dhw_from_sst(daily)
    dy = {y: [(d, v["dhw"]) for d, v in calc.items() if int(d[:4]) == y]
          for y in {int(d[:4]) for d in calc}}
    hy = {y: [(d, v["hotspot"]) for d, v in calc.items() if int(d[:4]) == y] for y in dy}
    sy = {y: [(d, v["sst"]) for d, v in calc.items() if int(d[:4]) == y] for y in dy}
    for y in dy:
        agg = _aggregate_year(dy[y], None, hotspot_vals=hy.get(y), sst_vals=sy.get(y),
                              official_baa=False)
        if agg:
            years[y] = agg
    src = ("卫星/再分析日 SST 按 NOAA CRW 定义重算"
           f"（MMM 基准期 1991–2020；{d0[:4]} 起）")
    daily_dhw = {d: float(v["dhw"]) for d, v in calc.items()}
    return years, src, daily_dhw


# ------------------------------------------------------------------ 本地 42 年历史档案兜底
_ARCHIVE_CACHE = None


def _load_archive() -> dict | None:
    """读取本地 1985–2026 官方 NOAA CRW 逐格点档案。
    这是 42 年历史年份的权威兜底来源：实时 API 拉不到历史年时用它。

    两个档案来源（2026-12-09 修复）：
      1) climate_index.json  —— 西沙海域（16–17°N, 111–112°E），字段名 max/ge4/ge8/peak/daa...
      2) site_profiles.json  —— 南沙海域（4–5°N, 118–119°E），544 格点，字段名 dhwPeak/
                                 daysDhwGe4/daysDhwGe8/peakDate/baaMax ...
    旧版只读 1)，导致南沙站点（中枢/美济/礼乐滩）历史年全部"档案缺失→实时降级"，
    看不到 42 年热压力频率。此处统一载入并把 2) 的字段名归一化到 1) 的口径，
    archive_year 无需区分来源即可查询。
    """
    global _ARCHIVE_CACHE
    if _ARCHIVE_CACHE is not None:
        return _ARCHIVE_CACHE
    merged: dict[str, dict] = {}

    # 来源 1：西沙（原生口径）
    p1 = ROOT / "data" / "noaa" / "climate_index.json"
    try:
        obj = json.loads(p1.read_text(encoding="utf-8"))
        for y, cells in (obj.get("years", {}) or {}).items():
            slot = merged.setdefault(str(y), {})
            for k, v in cells.items():
                if k == "_meta":
                    continue
                slot[k] = v
    except Exception:
        pass

    # 来源 2：南沙（字段归一化到来源 1 口径）
    p2 = ROOT / "data" / "noaa" / "site_profiles.json"
    try:
        obj2 = json.loads(p2.read_text(encoding="utf-8"))
        for cell_key, cell in (obj2.get("cells", {}) or {}).items():
            for y, v in (cell.get("years", {}) or {}).items():
                slot = merged.setdefault(str(y), {})
                if cell_key in slot:      # 西沙已有同键，不覆盖
                    continue
                slot[cell_key] = {
                    "max": v.get("dhwPeak") or 0,
                    "ge4": v.get("daysDhwGe4") or 0,
                    "ge8": v.get("daysDhwGe8") or 0,
                    "peak": v.get("peakDate") or "",
                    "baa": v.get("baaMax") or 1,
                    "hotspotMax": None,
                    "day": 0,
                    "baaSource": "本地 NOAA CRW 南沙 544 格点档案",
                    "_archive": "site_profiles",
                }
    except Exception:
        pass

    _ARCHIVE_CACHE = merged
    return _ARCHIVE_CACHE


def reload_archive() -> dict:
    """档案增量落盘后热重载：清进程内缓存，下次查询即读新文件（无需重启服务）。"""
    global _ARCHIVE_CACHE
    before = len(_ARCHIVE_CACHE or {})
    _ARCHIVE_CACHE = None
    after = _load_archive()
    return {"ok": after is not None, "yearsBefore": before, "yearsAfter": len(after or {})}


def archive_year(lat: float, lon: float, year: int) -> dict | None:
    """从本地 42 年档案取某坐标某年的热压力摘要。

    档案格点是 0.25° 抽稀（键如 16.325_112.325 / 17.075_112.575），
    站点坐标多为任意小数（16.834,112.338）。旧版先按 0.05° 网格拼 key 再
    ±1 格兜底，且容差仅 sqrt(0.09)=0.3°，导致礼乐滩(0.476°)、礁区中枢(0.843°)
    等明明在档案覆盖区内的站点也取不到。改为直接对当年全部格点做最近邻搜索，
    容差放宽到 0.5°（覆盖 0.25° 抽稀网格的半对角 ~0.18°，并为站点—格点
    中心偏移留余量；超过 0.5° 视为海岛无代表格点，仍走实时通道降级）。"""
    arch = _load_archive()
    y = arch.get(str(year))
    if not y:
        return None
    best, bd = None, 1e9
    for k, v in y.items():
        if k == "_meta":
            continue
        try:
            ka, ko = (float(x) for x in k.split("_"))
        except Exception:
            continue
        d = (ka - lat) ** 2 + (ko - lon) ** 2
        if d < bd:
            bd, best = d, v
    if bd > 0.25:          # sqrt(0.25)=0.5° 容差
        return None
    cell = best
    if not cell:
        return None
    dhw = float(cell.get("max") or 0)
    baa = int(cell.get("baa") or baa_from_dhw(dhw))
    return {
        "dhwMax": round(dhw, 2), "baa": min(baa, 5),
        "baaLabel": BAA_LABEL.get(min(baa, 5), BAA_LABEL[4]),
        "daysDhwGe4": int(cell.get("ge4") or 0), "daysDhwGe8": int(cell.get("ge8") or 0),
        "peakDate": str(cell.get("peak") or f"{year}-08-01"),
        "hotspotMax": cell.get("hotspotMax"), "sstMax": None,
        "coverageDays": int(cell.get("day") or 0),
        "baaSource": cell.get("baaSource", "本地 NOAA CRW 42 年档案"),
        "fromArchive": True,
    }


# ------------------------------------------------------------------ 缓存
def _cache_path(lat: float, lon: float) -> Path:
    la, lo = round(lat / 0.05) * 0.05, round(lon / 0.05) * 0.05
    return CACHE_DIR / f"series_{la:.3f}_{lo:.3f}.json"


def _load_cache(path: Path, refresh: bool = False) -> dict | None:
    if refresh or not path.exists():
        return None
    try:
        obj = json.loads(path.read_text(encoding="utf-8"))
        if time.time() - obj.get("_cachedAt", 0) <= CACHE_TTL_HOURS * 3600:
            return obj
    except Exception:
        pass
    return None


def _save_cache(path: Path, years: dict[int, dict], source: str, daily_dhw: dict[str, float] | None = None):
    try:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        obj = {"_cachedAt": time.time(), "source": source,
               "years": {str(k): v for k, v in years.items()}}
        if daily_dhw:
            obj["daily"] = {k: round(float(v), 3) for k, v in daily_dhw.items()}
        path.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass


# ------------------------------------------------------------------ 对外接口
def _month_aggregate(daily_dhw: dict[str, float], year: int, month: int) -> dict | None:
    """从逐日 DHW 聚合某年某月的热压力摘要。"""
    vals = [(d, v) for d, v in daily_dhw.items()
            if int(d[:4]) == year and int(d[5:7]) == month and v == v]
    if not vals:
        return None
    mx = max(v for _, v in vals)
    peak = next(d for d, v in vals if v == mx)
    baa = baa_from_dhw(mx)
    return {"year": year, "month": month, "dhwMax": round(mx, 2),
            "baa": baa, "baaLabel": BAA_LABEL[baa],
            "daysDhwGe4": sum(1 for _, v in vals if v >= 4),
            "days": len(vals), "peakDate": peak, "verdict": dhw_verdict(mx)}


def context_for(lat: float, lon: float, year: int | None = None,
                refresh: bool = False, month: int | None = None) -> dict[str, Any]:
    """查询任意坐标、任意年份（1985–当年，共 42 年）、可选月份（1–12）的 NOAA 热应激背景。

    year=None → 当年；month=None → 全年；month=1..12 → 该月热压力摘要（附加 monthly 字段）。
    当年（未过完）数据拉到今天为止，返回 partialYear=True 与 dataThrough，绝不伪造未来数据。
    缓存 12h 有效；refresh=True 忽略缓存重新拉取（对应"每次调用都是最新"的实时更新逻辑）。
    """
    lat, lon = float(lat), float(lon)
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return {"ok": False, "error": f"坐标越界：({lat}, {lon})"}
    today = date.today()
    if year is None:
        year = today.year
    year = int(year)
    if year < 1985 or year > today.year + 1:
        return {"ok": False, "year": year,
                "error": f"年份 {year} 超出 NOAA CRW 可用范围（1985–{today.year}）",
                "availableYears": list(range(today.year, 1984, -1))}
    if month is not None:
        month = int(month)
        if month < 1 or month > 12:
            return {"ok": False, "year": year, "month": month, "error": "月份须为 1–12"}

    cp = _cache_path(lat, lon)
    cached = _load_cache(cp, refresh)
    daily_dhw: dict[str, float] = {}
    if cached:
        years = {int(k): v for k, v in cached.get("years", {}).items()}
        source = cached.get("source", "")
        daily_dhw = {k: float(v) for k, v in (cached.get("daily") or {}).items()}
    else:
        # 按需拉取：历史年拉全年，当年拉到今天（未过完不伪造未来）。
        # LOOKBACK_YEARS=42 → 一次覆盖完整档案；缓存 12h，非每次全量重拉。
        end_year = min(year, today.year)
        y0 = max(1985, end_year - LOOKBACK_YEARS + 1)
        d0 = f"{y0}-01-01"
        d1 = f"{end_year}-12-31" if year < today.year else today.isoformat()
        years, source, daily_dhw = _fetch_all(lat, lon, d0, d1)
        if years:
            _save_cache(cp, years, source, daily_dhw)

    # —— 42 年档案兜底：实时 API 通常只回近几年，历史年份从本地官方档案补齐 ——
    # 这样"可查年份"始终覆盖 1985–当年，往年热压力都可识别；当年仍优先用实时数据。
    for y in range(1985, today.year + 1):
        if y in years:
            continue
        a = archive_year(lat, lon, y)
        if a:
            years[y] = a
    if (source and "档案" not in source):
        source = (source + " + 本地 NOAA CRW 42 年官方档案").strip(" +")

    cur = years.get(year)
    if not cur:
        avail = sorted(years, reverse=True)
        return {"ok": False, "year": year,
                "error": (f"该坐标 {year} 年暂无实时数据"
                          + (f"（可查年份：{avail[0]}–{avail[-1]}）" if avail else "")),
                "source": source or "NOAA CRW / Open-Meteo Marine",
                "availableYears": avail or list(range(today.year, 1984, -1))}

    # 历史对比：所选年份之前的全部观测年（最多取近 10 年做典型值，档案本身返回完整）
    prev_years = sorted((y for y in years if y < year), reverse=True)
    hist = [{"year": y, "dhwMax": years[y]["dhwMax"], "baa": years[y]["baa"]}
            for y in prev_years]
    base = hist[:10]
    typical = round(sum(h["dhwMax"] for h in base) / len(base), 2) if base else None
    anomaly = round(cur["dhwMax"] - typical, 2) if typical is not None else None

    partial = (year == today.year)
    result = {
        "ok": True,
        "year": year,
        "month": month,
        "partialYear": partial,
        "dataThrough": today.isoformat() if partial else f"{year}-12-31",
        "gridCell": {"lat": round(lat, 3), "lon": round(lon, 3), "distanceDeg": 0.0},
        "queryPoint": {"lat": round(lat, 4), "lon": round(lon, 4)},
        "dhwMax": cur["dhwMax"],
        "baa": cur["baa"],
        "baaLabel": cur["baaLabel"],
        "riskScore": BAA_RISK.get(cur["baa"], 0.5),
        "daysDhwGe4": cur["daysDhwGe4"],
        "daysDhwGe8": cur["daysDhwGe8"],
        "peakDate": cur["peakDate"],
        "verdict": dhw_verdict(cur["dhwMax"]),
        "hotspotMax": cur.get("hotspotMax"),
        "sstMax": cur.get("sstMax"),
        "sstMean": None,
        "sstAnomalyMax": cur.get("hotspotMax"),
        "baaDays": None,
        "baaSource": cur.get("baaSource"),
        "typicalDhwMax": typical,
        "anomalyVsOtherYears": anomaly,
        "anomalyNote": (f"比近 {len(base)} 年平均高 {anomaly:+.2f} °C-weeks"
                        if anomaly is not None else "历史对比数据不足"),
        "history": hist,
        "monthlyProfile": (  # 12 个月典型热压力，供月份选择器展示
            [{"month": mm, "dhwMax": round(_ma["dhwMax"], 2) if _ma else 0.0}
             for mm in range(1, 13)
             for _ma in [_month_aggregate(daily_dhw, year, mm)]]
        ) if daily_dhw else [],
        "source": source or cur.get("baaSource", "NOAA CRW"),
        "availableYears": sorted(years, reverse=True) or list(range(today.year, 1984, -1)),
        "withinGrid": True,
        "live": True,
        "coverageBBox": None,
    }
    if month is not None:
        ma = _month_aggregate(daily_dhw, year, month)
        if ma:
            # 指定月份时，主指标切换为该月
            result.update({"dhwMax": ma["dhwMax"], "baa": ma["baa"],
                           "baaLabel": ma["baaLabel"], "peakDate": ma["peakDate"],
                           "verdict": ma["verdict"], "daysDhwGe4": ma["daysDhwGe4"],
                           "monthsScope": month})
            result["monthly"] = ma
        else:
            result["monthly"] = None
            result["monthNote"] = f"{year} 年 {month} 月暂无逐日数据"
    return result


def main():
    ap = argparse.ArgumentParser(description="NOAA 实时热应激查询（任意经纬度）")
    ap.add_argument("--lat", type=float, required=True)
    ap.add_argument("--lon", type=float, required=True)
    ap.add_argument("--year", type=int)
    ap.add_argument("--refresh", action="store_true", help="忽略磁盘缓存重新拉取")
    args = ap.parse_args()
    print(json.dumps(context_for(args.lat, args.lon, args.year, refresh=args.refresh),
                     ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
