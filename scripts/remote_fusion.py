# -*- coding: utf-8 -*-
"""遥感 × 传感器 × 摄像头 融合引擎（面向真实场景）
================================================================
把原本割裂的三条数据链合成一个闭环：

  卫星遥感(NOAA CRW)  ──粗筛──>  疑似热压力礁区清单
          │                              │
          │                              v
          │                    摄像头惰性抓拍 / 巡护任务
          │                              │
          v                              v
   反哺训练标签 <── 现场精判(v17/Agent) <──┘
          ^                              │
          │                              v
   增强档位自适应 <── 传感器(浊度/温度) ── 研判上下文

三个对外函数：
  screen_sites()      —— B 路径：用真实 NOAA CRW（档案+实时）给站点群做热压力粗筛排序
  fusion_context()    —— 融合：某站点的 遥感 + 传感器 + 摄像头 统一上下文，供 App/研判共用
  training_signal()   —— C 路径：把遥感/传感器观测转成训练增强档位与采样权重建议

设计原则：
  · 只用项目里真实存在的数据源，不伪造；
  · 数据缺失时明确降级并标注 source/limitation，不硬编数字；
  · 纯标准库，可被 FastAPI 同步调用，也可命令行单测。
"""
import json
import math
import sys
from pathlib import Path
from datetime import date

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import noaa_live

DATA = ROOT / "data"
REGIONS_DIR = DATA / "noaa_regions"   # 39 个真实站点（南海21 + 珊瑚金三角15 + 其他印太6）

# 站点注册表：直接读项目已有的真实站点数据（南海 + 珊瑚金三角全覆盖）。
# 每个站点文件含 siteId/nameCn/lat/lon/region 与 2022–2026 真实卫星热压力 years。
_REGION_SITES_CACHE = None


def _region_sites() -> list[dict]:
    """从 data/noaa_regions/*.json 读取全部真实站点（权威站点表）。"""
    global _REGION_SITES_CACHE
    if _REGION_SITES_CACHE is not None:
        return _REGION_SITES_CACHE
    out = []
    for f in sorted(REGIONS_DIR.glob("*.json")):
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            continue
        if not d.get("siteId") or d.get("lat") is None:
            continue
        out.append({
            "id": d["siteId"], "name": d.get("nameCn") or d["siteId"],
            "lat": float(d["lat"]), "lon": float(d["lon"]),
            "region": d.get("region") or "其他",
            "source": d.get("source") or "",
            "years": d.get("years") or {},
            "file": str(f.relative_to(ROOT)),
        })
    _REGION_SITES_CACHE = out
    return out

# NOAA CRW 官方 Bleaching Alert Area 等级（0=无,1=关注,2=白化警告,3=白化,4=严重白化,5=死亡）
BAA_LABEL = {0: "无热压力", 1: "关注", 2: "白化警告", 3: "白化", 4: "严重白化", 5: "广泛死亡"}


def _sites() -> list[dict]:
    """站点表：noaa_regions 真实站点优先（南海+珊瑚金三角），sites.json 可补充自定义。"""
    sites = _region_sites()
    p = DATA / "sites.json"
    if p.exists():
        try:
            obj = json.loads(p.read_text(encoding="utf-8"))
            extra = obj.get("sites", obj) if isinstance(obj, dict) else obj
            known = {s["id"] for s in sites}
            for s in extra or []:
                if s.get("id") not in known:
                    sites.append(s)
        except Exception:
            pass
    return sites


def _cams() -> list[dict]:
    p = DATA / "cameras.json"
    if not p.exists():
        return []
    try:
        return json.loads(p.read_text(encoding="utf-8")) or []
    except Exception:
        return []


def _nearest_cam(lat, lon, max_deg=1.0):
    best, bd = None, 1e9
    for c in _cams():
        if c.get("lat") is None or c.get("lon") is None:
            continue
        d = (float(c["lat"]) - lat) ** 2 + (float(c["lon"]) - lon) ** 2
        if d < bd:
            bd, best = d, c
    return (best, round(math.sqrt(bd), 3)) if best and bd <= max_deg ** 2 else (None, None)


# ---------------------------------------------------------------- B 路径：站点粗筛
def screen_sites(year: int | None = None, region: str | None = None) -> dict:
    """用真实 NOAA CRW 给站点群做热压力粗筛，返回按风险降序的复核优先级清单。

    每个站点给出：当年 DHW/BAA（实时优先、档案兜底）+ 历史告警年数 + 优先级。
    这是"卫星粗筛 → 决定哪些礁区该派摄像头/潜水员去复核"的决策依据。
    """
    y = int(year or date.today().year)
    sy = str(y)
    rows = []
    for s in _sites():
        if region and s.get("region") != region:
            continue
        lat, lon = float(s["lat"]), float(s["lon"])
        years = s.get("years") or {}          # 站点文件里的真实多年数据（2022–2026）

        # 当年值：优先站点文件的真实数据，其次实时/档案查询
        cy = years.get(sy) or {}
        dhw = float(cy.get("dhwMax") or 0)
        baa = int(cy.get("baaMax") or 0)
        src = s.get("source") or "noaa_regions 站点档案"
        if not cy:
            cur = noaa_live.context_for(lat, lon, y)
            dhw = float(cur.get("dhwMax") or 0)
            baa = int(cur.get("baa") or 0)
            src = cur.get("source") or src

        # 历史告警频率：从站点真实 years 统计（不依赖实时接口，覆盖南海+珊瑚金三角）
        alert_years = [int(k) for k, v in years.items()
                       if float(v.get("dhwMax") or 0) >= 4 or int(v.get("baaMax") or 0) >= 3]
        severe_years = [int(k) for k, v in years.items()
                        if float(v.get("dhwMax") or 0) >= 8 or int(v.get("baaMax") or 0) >= 4]
        score = baa * 2 + (2 if len(alert_years) >= 2 else (1 if alert_years else 0))
        level = "高" if (baa >= 3 or dhw >= 4) else ("中" if (baa >= 2 or dhw >= 2) else "低")
        rows.append({
            "id": s.get("id"), "name": s.get("name"), "region": s.get("region"),
            "lat": lat, "lon": lon,
            "dhw": round(dhw, 2), "baa": baa, "baaLabel": BAA_LABEL.get(min(baa, 5), "未知"),
            "currentSource": src,
            "historySpan": f"{min(years,key=int)}~{max(years,key=int)}" if years else "无档案",
            "alertYears": sorted(alert_years), "severeYears": sorted(severe_years),
            "priorityScore": score, "priority": level,
            "dataOk": bool(cy) or dhw > 0,
        })
    rows.sort(key=lambda r: (-r["priorityScore"], -r["dhw"]))
    regions = sorted({s.get("region") for s in _sites() if s.get("region")})
    return {
        "ok": True, "year": y,
        "source": "项目真实站点档案 data/noaa_regions（南海+珊瑚金三角）+ NOAA CRW",
        "regions": regions, "siteCount": len(rows),
        "method": "卫星热压力粗筛：站点真实 BAA/DHW + 历史告警频率 → 复核优先级",
        "sites": rows,
        "limitation": "遥感仅反映热压力，不等于现场白化；种级/白化比例须由水下影像与传感器复核确认。",
    }


# ---------------------------------------------------------------- 融合上下文
def fusion_context(lat, lon, site_name="", sensor: dict | None = None) -> dict:
    """某站点的 遥感 + 传感器 + 摄像头 统一上下文，供 App 卡片与 Agent 研判共用。

    sensor 形如 {"sst":30.2,"dhw":3.1,"salinity":34.2,"ph":8.1,"turbidity":2.1,"do":6.0}
    """
    lat, lon = float(lat), float(lon)
    cur = noaa_live.context_for(lat, lon)
    cam, cam_dist = _nearest_cam(lat, lon)
    dhw_remote = float(cur.get("dhwMax") or 0)
    baa = int(cur.get("baa") or 0)

    # 传感器与遥感交叉校验：浊度高 → 光学遥感置信度下降，以现场为准
    turb = float((sensor or {}).get("turbidity") or 0)
    remote_conf = "高"
    notes = []
    if turb >= 5:
        remote_conf = "低"
        notes.append(f"浊度 {turb} NTU 偏高：卫星光学信号受水体衰减影响，白化判断以水下影像/传感器为准")
    elif turb >= 2:
        remote_conf = "中"
        notes.append(f"浊度 {turb} NTU：卫星信号轻度衰减，建议现场复核")

    sst_s = (sensor or {}).get("sst")
    if sst_s is not None and dhw_remote > 0:
        notes.append(f"现场海温 {sst_s}℃ 与遥感 DHW {dhw_remote:.2f} 联合研判热压力")

    return {
        "ok": bool(cur.get("ok")), "site": site_name, "lat": lat, "lon": lon,
        "remote": {
            "dhw": round(dhw_remote, 2), "baa": baa, "baaLabel": BAA_LABEL.get(baa, "未知"),
            "source": cur.get("source") or "NOAA CRW", "fromArchive": bool(cur.get("fromArchive")),
            "confidence": remote_conf,
        },
        "sensor": {"provided": bool(sensor), **(sensor or {})},
        "camera": ({"id": cam["id"], "name": cam.get("name"), "lat": cam.get("lat"), "lon": cam.get("lon"),
                    "distanceDeg": cam_dist, "url": cam.get("url")} if cam else None),
        "reviewRecommended": (baa >= 2 or dhw_remote >= 4 or remote_conf == "低"),
        "notes": notes,
        "limitation": "多源联合判别为辅助决策；正式结论按 GB/T 45025-2024 与现场取样执行。",
    }


# ---------------------------------------------------------------- C 路径：反哺训练
def training_signal(water_type: str = "coastal", turbidity: float | None = None,
                    dhw: float | None = None) -> dict:
    """把遥感/传感器观测转成训练侧信号（对应 degrade_underwater.py 的物理档位）。

    · 水体类型/浊度 → 建议的水下退化增强档位（L1近岸~L4恶劣）
    · 高 DHW 年份 → 建议提高白化样本采样权重（热压力年更可能伴随白化）
    用于 v18/v19 训练时按站点环境自适应增强，提升跨海域泛化。
    """
    LEVELS = ["L1_near", "L2_typical", "L3_far", "L4_harsh"]
    if turbidity is not None:
        idx = 0 if turbidity < 1 else (1 if turbidity < 3 else (2 if turbidity < 6 else 3))
    else:
        idx = {"clear": 0, "coastal": 1, "turbid": 3}.get(water_type, 1)
    bleach_boost = 1.0
    if dhw is not None and dhw >= 8:
        bleach_boost = 1.5
    elif dhw is not None and dhw >= 4:
        bleach_boost = 1.25
    return {
        "ok": True,
        "degrade_levels": LEVELS[max(0, idx - 1): idx + 2],  # 主档 + 相邻档，增加多样性
        "primary_level": LEVELS[idx],
        "bleach_sample_weight": bleach_boost,
        "rationale": f"水体/浊度→退化档位 {LEVELS[idx]}；DHW={dhw} → 白化样本权重 ×{bleach_boost}",
        "note": "供训练脚本调用；实际增强强度以 degrade_underwater.py 的 Jerlov 参数为准。",
    }


if __name__ == "__main__":
    print(json.dumps(screen_sites(), ensure_ascii=False, indent=2)[:1200])
    print("---")
    print(json.dumps(fusion_context(4.4, 118.8, "南沙中枢", {"turbidity": 6.2, "sst": 30.5}),
                     ensure_ascii=False, indent=2)[:900])
    print("---")
    print(json.dumps(training_signal("turbid", turbidity=6.2, dhw=6.5), ensure_ascii=False, indent=2))
