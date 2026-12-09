#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
agent.tools —— ③ 工具路由调度编排（工具注册表 + 超时重试 + 异常分流）
=======================================================================
所有能力都封装成「工具」，Agent 只认注册表，不直接碰模型对象：

  quality_gate     拍摄质量闸门（perception.quality）
  segment_cover    底栖覆盖率分割（原有 SegFormer 权重，不改）
  bleach_classify  白化判别（原有微调 NOAA 二分类主判据 + Beit 交叉验证）
  species_identify 属 → 种识别（BioCLIP + 区域先验 + 可选探针）
  point_bind       经纬度 → 监测点位绑定（含 60/150 km 距离闸门）
  thermal_stress   气候热压力与韧性（区域往年序列 + 传感器时序）
  kb_retrieve      国标/规范 RAG 检索（结论可溯源）
  gb_grade         GB/T 45025-2024 三级评估
  priority_rank    多因子投放优先级（白化/脆弱性/种质抗逆/可达性）
  alert_dispatch   阈值告警（沿用 APP 告警模板字段）
  review_ticket    低置信/缺数据 → 复核工单（回传原有复核页面）
  report_generate  中英管护报告（HTML/PDF，复用原导出格式）
  memory_recall    同点位历史上下文（避免重复计算）

统一执行协议：`call(name, ctx)` → {"ok", "result", "ms", "attempts", "error", "skipped"}
异常分流：可重试错误（超时/显存不足）重试 N 次；不可恢复错误直接标记，交由
         反思环节决定是否开复核工单，绝不因为一个工具失败而让整次研判崩掉。
"""
from __future__ import annotations

import json
import time
import traceback
from dataclasses import dataclass, field
from typing import Any, Callable

from . import config, memory
from .knowledge import kb as get_kb

try:
    import reef_regions as RR
except ImportError:            # 测试环境
    RR = None

try:
    import noaa_live as NL
except ImportError:            # 测试环境
    NL = None


# ---------------------------------------------------------------- 工具描述
@dataclass
class ToolSpec:
    name: str
    label: str
    fn: Callable[[dict], dict]
    requires: list[str] = field(default_factory=list)
    timeout: float = config.TOOL_TIMEOUT
    retries: int = config.TOOL_RETRIES
    optional: bool = False
    outputs: list[str] = field(default_factory=list)


class ToolRegistry:
    def __init__(self, tools: list[ToolSpec] | None = None):
        self._tools: dict[str, ToolSpec] = {t.name: t for t in (tools or build_tools())}

    def names(self) -> list[str]:
        return list(self._tools)

    def describe(self) -> list[dict]:
        return [{"name": t.name, "label": t.label, "requires": t.requires,
                 "optional": t.optional, "timeout": t.timeout, "outputs": t.outputs}
                for t in self._tools.values()]

    def get(self, name: str) -> ToolSpec | None:
        return self._tools.get(name)

    def call(self, name: str, ctx: dict) -> dict:
        t = self._tools.get(name)
        if not t:
            return {"ok": False, "error": f"未注册的工具 {name}", "attempts": 0, "ms": 0}
        attempts, last = 0, None
        t0 = time.perf_counter()
        while attempts <= t.retries:
            attempts += 1
            try:
                out = t.fn(ctx)
                if out is None:
                    out = {}
                ms = round((time.perf_counter() - t0) * 1000, 1)
                if ms > t.timeout * 1000:
                    return {"ok": False, "error": f"超时（{ms:.0f}ms > {t.timeout*1000:.0f}ms）",
                            "result": out, "attempts": attempts, "ms": ms, "timeout": True}
                return {"ok": True, "result": out, "attempts": attempts, "ms": ms}
            except Exception as e:
                last = f"{type(e).__name__}: {e}"
                ctx.setdefault("_errors", []).append({"tool": name, "error": last,
                                                      "tb": traceback.format_exc()[-600:]})
                if not _retryable(e):
                    break
                time.sleep(0.4 * attempts)
        ms = round((time.perf_counter() - t0) * 1000, 1)
        return {"ok": False, "error": last or "未知错误", "attempts": attempts, "ms": ms}


class ToolUnavailable(RuntimeError):
    pass


def _retryable(e: Exception) -> bool:
    msg = f"{type(e).__name__}: {e}"
    return any(k in msg for k in ("Timeout", "timeout", "CUDA", "out of memory",
                                  "Connection", "temporarily", "锁", "busy"))


# ---------------------------------------------------------------- 具体工具实现
def _deps(ctx: dict) -> dict:
    d = ctx.get("deps") or {}
    return d


def t_quality_gate(ctx: dict) -> dict:
    from .perception import quality
    img = ctx.get("image")
    if img is None:
        q = ctx.get("imageQuality") or {}
        return {"level": q.get("level", "unknown"), "usable": q.get("usable", True),
                "issues": q.get("issues") or [], "source": "upstream"}
    q = quality(img)
    return {**q, "source": "perception"}


def t_enhance_image(ctx: dict) -> dict:
    """水下图像增强复原：去雾/白平衡/CLAHE/去噪，输出优化图像供下游分类。"""
    from . import underwater_enhance as UE
    img = ctx.get("image")
    if img is None:
        raise ValueError("缺少图像")
    q = ctx.get("quality_gate") or {}
    # 质量闸门判定不可用时不强做增强（避免放大无效画面噪声）
    if q.get("usable") is False:
        return {"applied": False, "reason": "原图质量不合格，建议重拍后再增强"}
    enhanced, rep = UE.enhance(img)
    ctx["_enhancedImage"] = enhanced
    return rep


def t_segment_cover(ctx: dict) -> dict:
    fn = _deps(ctx).get("segment_cover")
    if not fn:
        raise ToolUnavailable("分割模型未注入（serve_fusion.load_models 未就绪）")
    img = ctx.get("image")
    if img is None:
        raise ValueError("缺少图像")
    r = fn(img)
    ctx["_pred"] = r.get("pred")
    ctx["_groups"] = r.get("groups")
    cover = r.get("cover") or {}
    if cover and ctx.get("sensor") is None:
        pass
    return {"cover": cover, "groups": r.get("groups") or {},
            "topClasses": r.get("topClasses") or [],
            "coralPixels": r.get("coralPixels"),
            "model": r.get("model", "segformer_coralscapes")}


def t_bleach_classify(ctx: dict) -> dict:
    fn = _deps(ctx).get("bleach")
    if not fn:
        raise ToolUnavailable("白化模型未注入")
    img = ctx.get("image")
    if img is None:
        raise ValueError("缺少图像")
    r = fn(img) or {}
    if not r:
        raise ValueError("白化模型返回空结果")
    # 与分割口径互相校验：珊瑚占比过低时提示结论适用性
    cover = (ctx.get("segment_cover") or {}).get("cover") or {}
    note = None
    if cover and (cover.get("coralTotalPct") or 0) < config.MIN_CORAL_COVER:
        note = "画面珊瑚像素占比很低，白化结论主要反映全图色调，建议靠近珊瑚主体重拍"
    return {**r, "applicabilityNote": note}


def t_bleach_grade(ctx: dict) -> dict:
    """白化五级细分（健康/轻度/中度/重度/死亡）：分割像素口径 + 模型交叉校验。

    同时产出「健康构成」多源自洽研判（活/部分白化/完全白化/死亡），
    解决"活珊瑚+沙砾=100%其他全0"与"死珊瑚与白化无关"两处展示矛盾。
    """
    from . import bleach_grade as BG
    from . import health_composition as HC
    cover = (ctx.get("segment_cover") or {}).get("cover") or {}
    bleach = ctx.get("bleach_classify") or {}
    thermal = ctx.get("thermal_stress") or {}
    r = BG.grade_bleaching(cover, bleach)
    # 多源融合的健康构成（自洽：四项之和=100%，死亡与白化正相关）
    try:
        comp = HC.build_health_composition(cover, bleach, r, thermal)
        r["healthComposition"] = comp
        ctx["_healthComposition"] = comp
    except Exception as e:
        r["healthCompositionError"] = f"{type(e).__name__}: {e}"
    ctx["_bleachGrade"] = r
    return r


def t_cots_detect(ctx: dict) -> dict:
    """长棘海星专项检测（滑窗→探针→NMS）：数量/坐标/风险等级。"""
    from . import cots_detector
    img = ctx.get("image")
    if img is None:
        raise ValueError("缺少图像")
    return cots_detector.detect(img)


def t_species_identify(ctx: dict) -> dict:
    from . import species_id
    img = ctx.get("image")
    if img is None:
        raise ValueError("缺少图像")
    deps = _deps(ctx)
    genus_hint = None
    if deps.get("classify_genus") and ctx.get("_pred") is not None:
        try:
            gr = deps["classify_genus"](img, ctx["_pred"]) or {}
            ctx["_genusRaw"] = gr
            genus_hint = gr.get("top") or None
        except Exception:
            genus_hint = None
    site = (ctx.get("point_bind") or {}).get("site") or {}
    key_species = site.get("keySpecies") or []
    ident = species_id.identifier()
    r = ident.identify(img, genus_top=genus_hint, site_key_species=key_species)
    if ctx.get("_genusRaw"):
        r["genusModelTop"] = ctx["_genusRaw"].get("top")
    return r


def t_point_bind(ctx: dict) -> dict:
    if RR is None:
        raise ToolUnavailable("reef_regions 不可用")
    lat, lon = ctx.get("lat"), ctx.get("lon")
    if lat is None or lon is None:
        pt = ctx.get("point") or {}
        lat, lon = pt.get("lat"), pt.get("lon")
    m = RR.match_point(lat, lon)
    if m.get("bound"):
        ctx["_siteId"] = m["site"]["id"]
        memory.upsert_point({
            "id": f"site:{m['site']['id']}", "name": m["site"]["nameCn"], "lat": m["site"]["lat"],
            "lon": m["site"]["lon"], "site_id": m["site"]["id"], "region": m["site"]["region"],
            "reef_type": m["site"]["reefType"],
            "note": f"{m['site']['country']} · {m['site']['subRegion']}"})
    elif m.get("level") == "neighbourhood":
        ctx["_siteId"] = m["site"]["id"]
    return m


def t_thermal_stress(ctx: dict) -> dict:
    """气候热压力：NOAA 实时查询（任意经纬度）为主，点位缓存历史为辅。

    用户自定位的经纬度不一定落在 39 个预置点位内，因此以 noaa_live 的实时
    结果作为权威结论；RR.forecast 仅在实时不可用时兜底，并保留其往年序列
    字段（history）供报告的"投放窗口"复用。
    """
    sid = ctx.get("_siteId")
    year = ctx.get("year")
    lat, lon = ctx.get("lat"), ctx.get("lon")
    out: dict[str, Any] = {"available": False}

    # ---- 主数据源：NOAA 实时（任意经纬度）----
    live = None
    if NL is not None and lat is not None and lon is not None:
        try:
            live = NL.context_for(lat, lon, year)
        except Exception:
            live = None
    if live and live.get("ok"):
        _hist = live.get("history") or []
        hist_view = {
            "available": bool(_hist),
            "series": _hist,
            "years": [h["year"] for h in _hist],
            # 与 RR.regional_history 同口径：近 N 年 DHW≥4 的年份占比
            "bleachingFrequency": (round(sum(1 for h in _hist if (h.get("dhwMax") or 0) >= 4)
                                         / len(_hist), 3) if _hist else 0.0),
            "bleachingYears": [h["year"] for h in _hist if (h.get("dhwMax") or 0) >= 4],
        }
        out = {
            "available": True,
            "live": True,
            "forecast": {
                "available": True,          # 前端气候卡据此渲染
                "year": live.get("year"),
                "dhwMax": live.get("dhwMax"),
                "daysDhw4": live.get("daysDhwGe4"),
                "daysDhw8": live.get("daysDhwGe8"),
                "baaMax": live.get("baa"),
                "baaLabel": live.get("baaLabel"),
                "level": live.get("verdict"),
                "peakMonth": (int(live["peakDate"][5:7]) if live.get("peakDate") else None),
                "typicalDhwMax": live.get("typicalDhwMax"),
                "anomalyVsHistory": live.get("anomalyVsOtherYears"),
                "anomalyNote": live.get("anomalyNote"),
                "source": live.get("source"),
                "queryPoint": live.get("queryPoint"),
                "history": hist_view,        # 前端往年对比 + t_priority_rank 都从这里读
            },
            "history": hist_view,
            "source": live.get("source"),
        }
    # ---- 兜底：点位列缓存历史（仅实时不可用时）----
    elif RR is not None and sid:
        f = RR.forecast(sid, year)
        out = {"available": bool(f.get("available")), "forecast": f,
               "history": f.get("history"), "source": f.get("source"),
               "live": False}

    # 传感器时序补充（现场实测）
    sensor = ctx.get("sensor") or {}
    feat = sensor.get("features") or {}
    if feat:
        out["sensor"] = {
            "sst": feat.get("sst") or feat.get("temperature"),
            "dhw": feat.get("dhw"),
            "ph": feat.get("ph"),
            "salinity": feat.get("salinity"),
            "coverage": sensor.get("coverage"),
            "issues": sensor.get("issues") or [],
        }
    # 韧性评分（用 gb_assessment 的既有口径，保持与国标一致）
    try:
        from gb_assessment import climate_resilience
        climate_for_res = {
            "ok": bool(out.get("available")),
            "dhwMax": (out.get("forecast") or {}).get("dhwMax"),
            "daysDhwGe4": (out.get("forecast") or {}).get("daysDhw4"),
            "daysDhwGe8": (out.get("forecast") or {}).get("daysDhw8"),
            "baa": (out.get("forecast") or {}).get("baaMax"),
            "anomalyVsOtherYears": (out.get("forecast") or {}).get("anomalyVsHistory"),
            "year": (out.get("forecast") or {}).get("year"),
        }
        out["resilience"] = climate_resilience(climate_for_res)
    except Exception as e:
        out["resilience"] = {"error": f"{type(e).__name__}: {e}"}
    if not out.get("available") and not feat:
        out["reason"] = ("实时 NOAA 查询与点位缓存均无数据，且无现场传感器："
                         "无法给出热压力结论（不编造）")
    return out


def t_kb_retrieve(ctx: dict) -> dict:
    q_parts = []
    bl = ctx.get("bleach_classify") or {}
    if bl.get("labelCn"):
        q_parts.append(f"白化 {bl.get('labelCn')} 分级 判定依据")
    th = ctx.get("thermal_stress") or {}
    if (th.get("forecast") or {}).get("dhwMax") is not None:
        q_parts.append("DHW 热应激 阈值 白化预警")
    if ctx.get("species_identify"):
        q_parts.append("种类数 种苗 选择 本地种")
    q_parts.append("国标 监测 指标 恢复率 评估")
    query = "；".join(q_parts)
    k = get_kb()
    hits = k.search(query, k=5)
    return {"query": query, "hits": hits,
            "citations": [{"doc": h["doc"], "section": h["section"], "title": h["title"],
                           "quote": h["text"][:140] + "…"} for h in hits[:3]]}


def t_gb_grade(ctx: dict) -> dict:
    """国标三级评估。参考值（修复目标/本底基线）可由请求传入；缺省用行业常用参考值，
    并在结果里标注"参考值可改"，避免把缺省值当成官方结论。"""
    from gb_assessment import assess_gb
    cover = (ctx.get("segment_cover") or {}).get("cover") or {}
    target = ctx.get("gbTarget") or {"coralCover": 0.60, "coralSpeciesCount": 15,
                                     "bleachingRate": 0.05, "mortalityRate": 0.05,
                                     "macroalgaeCover": 0.10}
    baseline = ctx.get("gbBaseline") or {"coralCover": 0.20, "bleachingRate": 0.10,
                                         "mortalityRate": 0.10, "macroalgaeCover": 0.20}
    sp = ctx.get("species_identify") or {}
    # 种类数指标：用种级候选（top5）覆盖的属集合作为"视场内可见种类"的保守代理
    region = {"reliable": bool(sp.get("top5")),
              "top": [{"genus": x.get("genus"), "species": x.get("scientificName"),
                       "confidence": x.get("confidence")} for x in (sp.get("top5") or [])]}
    if not region["top"]:
        region = ctx.get("_genusRaw") or {"reliable": False, "top": []}
    r = assess_gb(
        cover=cover,
        bleaching=ctx.get("bleach_classify"),
        coral_region=region,
        climate=(ctx.get("thermal_stress") or {}).get("forecast"),
        target=target, baseline=baseline,
    )
    r["referenceNote"] = ("修复目标与基线为可编辑参考值（默认：覆盖率 60%/20%、白化率 5%、"
                          "死亡率 5%、藻类 10%/20%），现场应按修复方案与历史本底替换")
    r["targetUsed"] = target
    r["baselineUsed"] = baseline
    return r


def t_priority_rank(ctx: dict) -> dict:
    """多因子投放优先级（⑦）。四个因子全部有来源、可解释、可追溯。

    bleaching      白化等级 + 白化占比（图像）
    vulnerability  气候脆弱性（区域往年热压力 + 韧性评分）
    germplasm      种质抗逆性（属/种耐热性，来自图鉴 + 文献共识）
    accessibility  管护可达性（点位/保护区/交通，专家赋值表）
    """
    cover = (ctx.get("segment_cover") or {}).get("cover") or {}
    bl = ctx.get("bleach_classify") or {}
    th = ctx.get("thermal_stress") or {}
    sp = ctx.get("species_identify") or {}
    site = (ctx.get("point_bind") or {}).get("site") or {}
    bound = (ctx.get("point_bind") or {}).get("bound")
    level = (ctx.get("point_bind") or {}).get("level")

    # ---- 1) 白化压力 ----
    ratio = float(cover.get("bleachingShareOfCoral") or 0)
    lab = (bl.get("label") or "").lower()
    lab_score = {"bleached": 75.0, "dead": 95.0, "healthy": 15.0}.get(lab, 45.0)
    conf = float(bl.get("confidence") or 0)
    has_bleach = bool(bl.get("label"))
    bleach_score = (min(100.0, 0.55 * lab_score * (0.6 + 0.4 * conf) + 0.45 * min(ratio * 220, 100))
                    if has_bleach else None)

    # ---- 2) 气候脆弱性 ----
    res = th.get("resilience") or {}
    stress = res.get("stressScore")
    if stress is None:
        f = th.get("forecast") or {}
        dhw = f.get("dhwMax")
        stress = None if dhw is None else min(100.0, float(dhw) * 9.0)
    hist = (th.get("forecast") or {}).get("history") or {}
    freq = hist.get("bleachingFrequency")
    if not isinstance(freq, (int, float)):
        # 兜底：从序列直接算，兼容新旧 history 结构
        series = hist.get("series") or []
        freq = (sum(1 for s in series if (s.get("dhwMax") or 0) >= 4) / len(series)
                ) if series else 0.0
    vuln = None
    if stress is not None:
        vuln = float(stress)
        if isinstance(freq, (int, float)):
            vuln = min(100.0, vuln * 0.75 + freq * 100 * 0.25)
        vuln = round(vuln, 1)

    # ---- 3) 种质抗逆性（耐热：低=更脆弱，更需要干预）----
    genus = ((sp.get("top1") or {}).get("genus") or
             ((sp.get("genusTop") or [{}])[0].get("genus") if sp.get("genusTop") else None))
    HEAT_TOL = {"Porites": 78, "Favites": 75, "Goniastrea": 74, "Dipsastraea": 72,
                "Montipora": 55, "Pocillopora": 52, "Acropora": 38, "Seriatopora": 40,
                "Stylophora": 45, "Millepora": 50, "Galaxea": 58, "Euphyllia": 60,
                "Goniopora": 62, "Fungia": 65, "Ctenactis": 65, "Pavona": 60,
                "Turbinaria": 66, "Echinopora": 60, "Acanthastrea": 68}
    tol = HEAT_TOL.get(genus, 55)
    germplasm = round(100 - tol, 1)     # 抗逆性越低 → 分值越高 → 越优先

    # ---- 4) 管护可达性 ----
    access = _access_score(site)

    factors = {
        "bleaching": {"score": (round(bleach_score, 1) if bleach_score is not None else None),
                      "weight": config.PRIORITY_WEIGHTS["bleaching"],
                      "detail": f"白化判读={bl.get('labelCn') or bl.get('label') or '—'}（置信 {conf:.0%}），"
                                f"白化占珊瑚 {ratio:.0%}"},
        "vulnerability": {"score": vuln, "weight": config.PRIORITY_WEIGHTS["vulnerability"],
                          "detail": (f"区域热压力 {th.get('forecast', {}).get('dhwMax')} °C-weeks，"
                                     f"韧性胁迫 {res.get('stressLevel') or '—'}，"
                                     f"近{len(hist.get('series') or [])}年白化年频次 "
                                     f"{(freq * 100):.0f}%" if vuln is not None else
                                     "无点位/传感器数据，气候脆弱性不可评估")},
        "germplasm": {"score": germplasm, "weight": config.PRIORITY_WEIGHTS["germplasm"],
                      "detail": f"优势属 {genus or '—'} 的耐热性赋值 {tol}/100（越低越脆弱）"},
        "accessibility": {"score": access["score"], "weight": config.PRIORITY_WEIGHTS["accessibility"],
                          "detail": access["reason"]},
    }
    avail = {k: v for k, v in factors.items()
             if v["score"] is not None and isinstance(v.get("weight"), (int, float))}
    if not avail:
        return {"available": False, "score": None, "label": "不可评估",
                "reason": "缺少可用因子", "factors": factors}
    wsum = sum(v["weight"] for v in avail.values()) or 1.0
    score = sum(v["score"] * v["weight"] for v in avail.values()) / wsum
    label = "高" if score >= 70 else ("中" if score >= 45 else "低")
    # 主导因子
    contrib = {k: v["score"] * v["weight"] / wsum for k, v in avail.items()}
    dominant = max(contrib, key=contrib.get)
    plan = _management_plan(dominant, factors, cover, bl, th, sp, site)
    return {
        "available": True, "score": round(score, 1), "label": label,
        "level": ("一级（优先投放与干预）" if label == "高" else
                  "二级（常规监测）" if label == "中" else "三级（观察为主）"),
        "factors": factors, "dominantFactor": dominant,
        "weights": config.PRIORITY_WEIGHTS,
        "managementPlan": plan,
        "coverageNote": ("点位未绑定，气候脆弱性与可达性按缺省处理，排序仅供同批次内部比较"
                         if not bound else None),
        "accessLevel": level,
    }


_ACCESS_TABLE = [
    ("海南岛", 88, "本岛岸礁，船程 <1 h，有常态监测站"),
    ("粤东", 85, "近岸，渔政与保护区巡护可达"),
    ("闽南", 82, "近岸保护区，巡护频次高"),
    ("北部湾", 78, "近岸，航程较短"),
    ("台湾", 72, "近岸但需协调属地管理"),
    ("西沙群岛", 42, "远海礁，需专项航次补给"),
    ("中沙群岛", 30, "远海，航程长、无常态驻守"),
    ("南沙群岛", 25, "远海礁，补给周期长"),
    ("东沙群岛", 45, "离岛，需协调航次"),
    ("越南中南部", 55, "境外合作点位，需联合管理"),
    ("沙巴", 62, "潜店与保护区协同，船程 1–2 h"),
    ("巴拉望", 58, "保护区+地方管理，船程较远"),
    ("苏禄海", 40, "远海环礁，需船宿支持"),
    ("民都洛", 55, "近岸但有管理空窗"),
    ("西巴布亚", 35, "偏远，交通依赖包机/长船程"),
    ("东努沙登加拉", 40, "偏远，季节性海况限制"),
    ("北苏拉威西", 60, "潜水旅游成熟，可达性较好"),
    ("东南苏拉威西", 38, "偏远，需长船程"),
    ("巴厘", 75, "交通便利，管理力量较强"),
    ("爪哇海", 70, "近首都圈，管理可达"),
    ("登嘉楼", 65, "近岸岛礁，船程 1 h"),
    ("帝汶", 32, "基础设施薄弱"),
    ("西省", 25, "远洋岛链，补给困难"),
    ("西新不列颠", 28, "偏远，依赖不定期船运"),
    ("马当", 35, "有研究站但交通不便"),
    ("琉球", 70, "近岸，监测体系完善"),
    ("大堡礁", 68, "船程远但有成熟管理计划"),
    ("马尔代夫", 50, "岛礁分散，依赖度假岛协同"),
    ("红海", 55, "船程中等，保护区网络较完善"),
    ("安达曼海", 48, "季节性开放，船宿为主"),
]


def _access_score(site: dict) -> dict:
    sub = site.get("subRegion") or ""
    region = site.get("region") or ""
    for key, sc, why in _ACCESS_TABLE:
        if key and key in sub:
            return {"score": float(sc), "reason": f"{sub}：{why}（专家赋值）"}
    if region == "南海":
        return {"score": 55.0, "reason": f"{sub or '南海'}：近岸可达性中等（缺省 55）"}
    if region == "珊瑚金三角":
        return {"score": 50.0, "reason": f"{sub or '珊瑚金三角'}：需船宿/包船（缺省 50）"}
    return {"score": 55.0, "reason": "无点位信息，可达性取缺省 55"}


def _management_plan(dominant, factors, cover, bl, th, sp, site) -> dict:
    f = th.get("forecast") or {}
    hist = f.get("history") or {}
    name = site.get("nameCn") or "该点位"
    base = {
        "bleaching": {
            "title": "急性热应激处置",
            "actions": ["加密监测至每周 1 次，记录白化/死亡个体比例",
                        "暂停该点位补植投放，待 DHW 回落至 4 以下再评估",
                        "对高价值母株做遮荫或移入原位保育区"],
            "window": "热浪过后 2–4 周复测，确认是否恢复",
        },
        "vulnerability": {
            "title": "气候脆弱性管控",
            "actions": [f"优先在 {name} 布设温度记录仪，补齐现场时序数据",
                        "把该点位纳入白化预警重点名单，预警等级 ≥2 即启动巡护",
                        "参照周边低热压力点位调整种苗来源"],
            "window": "下一轮升温季前完成布点",
        },
        "germplasm": {
            "title": "种质结构优化",
            "actions": ["增加耐热类群（块状 Porites/Favites/Goniastrea）比例",
                        "减少单一分枝状 Acropora 大面积种植，改为多物种混植",
                        "记录存活率差异，形成本地耐热家系名单"],
            "window": "下一投放批次调整配比",
        },
        "accessibility": {
            "title": "管护可达性提升",
            "actions": ["与属地保护区/潜店建立巡护协作，明确响应时限",
                        "布设固定样方与标牌，便于非专业人员复测",
                        "建立离线数据回传（岸站/船载）机制"],
            "window": "本季度内建立协作机制",
        },
    }.get(dominant, {"title": "常规管护", "actions": ["按季度复测"], "window": "常规"})
    base["dominant"] = dominant
    base["dominantLabel"] = factors[dominant]["detail"] if dominant in factors else ""
    if hist.get("bleachingYears"):
        base["historyHint"] = f"该点位近 {len(hist['bleachingYears'])} 年出现 DHW≥4：" + \
                              "、".join(str(y) for y in hist["bleachingYears"])
    return base


def t_alert_dispatch(ctx: dict) -> dict:
    """阈值告警：命中即写入告警台账（APP 原有告警页可直接读）。"""
    th = memory.get_thresholds()
    bl = ctx.get("bleach_classify") or {}
    cover = (ctx.get("segment_cover") or {}).get("cover") or {}
    therm = (ctx.get("thermal_stress") or {})
    f = therm.get("forecast") or {}
    pri = ctx.get("priority_rank") or {}
    point_id = ctx.get("pointId") or "unbound"
    alerts = []

    dhw = f.get("dhwMax")
    if isinstance(dhw, (int, float)):
        if dhw >= th["dhw_severe"]:
            alerts.append(("P1", f"DHW {dhw} ≥ {th['dhw_severe']}（严重白化+死亡风险）",
                           "立即启动应急巡护，限制人为扰动，准备白化分级复测"))
        elif dhw >= th["dhw_warn"]:
            alerts.append(("P2", f"DHW {dhw} ≥ {th['dhw_warn']}（白化预警）",
                           "加密监测，暂缓补植投放，关注未来 2 周热累积"))
    ratio = cover.get("bleachingShareOfCoral") or 0
    if ratio >= th["bleach_ratio"] and (bl.get("label") or "").lower() in ("bleached", "dead"):
        alerts.append(("P2", f"白化占珊瑚 {ratio:.0%} ≥ {th['bleach_ratio']:.0%}",
                       "记录白化个体位置，安排水下复核与影像留证"))
    dead = cover.get("deadPct") or 0
    if dead >= th["dead_ratio"]:
        alerts.append(("P1", f"死亡率 {dead:.0%} ≥ {th['dead_ratio']:.0%}",
                       "核查死亡原因（热应激/病害/敌害），必要时清理死亡骨骼"))
    vuln = ((pri.get("factors") or {}).get("vulnerability") or {}).get("score")
    if isinstance(vuln, (int, float)) and vuln >= th["vulnerability"]:
        alerts.append(("P2", f"气候脆弱性 {vuln} ≥ {th['vulnerability']}",
                       "纳入重点巡护名单，下一投放季优先安排耐热种质"))

    created = []
    for level, reason, advice in alerts:
        created.append(memory.add_alert(point_id, ctx.get("analysisId") or "", level, reason, advice,
                                        {"dhw": dhw, "bleachRatio": ratio, "siteId": ctx.get("_siteId")}))
    return {"triggered": len(created), "alerts": created,
            "thresholds": th,
            "template": {"title": "珊瑚礁风险告警", "fields": ["点位", "风险原因", "处置建议", "等级"]}}


def t_review_ticket(ctx: dict) -> dict:
    """把「不确定」变成可流转的工单，而不是硬给结论。"""
    reasons = []
    bl = ctx.get("bleach_classify") or {}
    sp = ctx.get("species_identify") or {}
    pb = ctx.get("point_bind") or {}
    q = ctx.get("quality_gate") or {}
    if q.get("usable") is False:
        reasons.append("拍摄质量不达标（画面模糊/过暗/过曝）")
    if bl and float(bl.get("confidence") or 0) < config.BLEACH_REVIEW:
        reasons.append(f"白化判读置信度 {float(bl.get('confidence') or 0):.0%} 低于 {config.BLEACH_REVIEW:.0%}")
    if bl.get("consensus", {}) and (bl["consensus"] or {}).get("review"):
        reasons.append("主判据与交叉验证模型分歧较大")
    if sp.get("level") in ("species_low", "genus"):
        reasons.append(f"种级证据不足（{sp.get('note') or '候选置信度低'}）")
    if not pb.get("bound"):
        reasons.append("未绑定监测点位，缺区域热压力背景")
    if not reasons:
        return {"needed": False}
    ctx.setdefault("_reviewReasons", reasons)
    return {"needed": True, "reasons": reasons, "status": "open"}


def t_report_generate(ctx: dict) -> dict:
    try:
        from report_export import build_report_from_analysis, export_report
    except Exception as e:
        raise ToolUnavailable(f"报告模块不可用：{e}")
    analysis = _analysis_payload(ctx)
    pr = build_report_from_analysis(analysis)
    site_name = ((ctx.get("point_bind") or {}).get("site") or {}).get("nameCn") or "珊瑚礁监测点位"
    paths = export_report(pr, config.REPORT_DIR, site_name=site_name,
                          analysis=analysis if isinstance(analysis, dict) and analysis else None)
    files = {}
    for k, p in (paths or {}).items():
        if p:
            files[k] = {"file": __import__("pathlib").Path(p).name,
                        "url": "/reports/" + __import__("pathlib").Path(p).name}
    return {"ready": bool(files), "files": files,
            "formats": sorted({k.split("_")[-1] for k in files}),
            "langs": sorted({k.split("_")[0] for k in files}),
            # 中英正文同时给到 APP（APP 原有「保育评估报告」折叠块直接用）
            "report": pr.get("report"), "reportEn": pr.get("reportEn")}


def t_memory_recall(ctx: dict) -> dict:
    point_id = ctx.get("pointId") or "unbound"
    query = ctx.get("question") or "珊瑚 白化 覆盖 优先级"
    ctx_hist = memory.point_context(point_id)
    sims = memory.recall(query, point_id=point_id, k=5)
    return {"pointContext": ctx_hist, "similar": sims,
            "repeat": (ctx_hist.get("count") or 0) > 0}


# ---------------------------------------------------------------- 组装
def _analysis_payload(ctx: dict) -> dict:
    """把工具结果整理成 report_export 认识的 /analyze 同形结构。"""
    return {
        "cover": (ctx.get("segment_cover") or {}).get("cover") or {},
        "bleaching": ctx.get("bleach_classify") or {},
        "coralRegion": ctx.get("_genusRaw") or {},
        "species": ctx.get("species_identify") or {},
        "climate": (ctx.get("thermal_stress") or {}).get("forecast") or {},
        "gbAssessment": ctx.get("gb_grade") or {},
        "priority": ctx.get("priority_rank") or {},
        "captureQuality": ctx.get("quality_gate") or {},
        "point": (ctx.get("point_bind") or {}).get("site") or {},
        "kbCitations": (ctx.get("kb_retrieve") or {}).get("citations") or [],
        "alerts": (ctx.get("alert_dispatch") or {}).get("alerts") or [],
    }


def build_tools() -> list[ToolSpec]:
    return [
        ToolSpec("quality_gate", "拍摄质量闸门", t_quality_gate, outputs=["level", "usable"]),
        ToolSpec("enhance_image", "水下浑浊图像增强复原", t_enhance_image,
                 requires=["quality_gate"], optional=True, outputs=["applied", "contrastGain"]),
        ToolSpec("segment_cover", "底栖覆盖率分割", t_segment_cover, requires=["quality_gate"],
                 outputs=["cover", "groups"]),
        ToolSpec("bleach_classify", "白化定量判别", t_bleach_classify,
                 requires=["segment_cover"], outputs=["label", "confidence", "consensus"]),
        ToolSpec("bleach_grade", "白化五级细分（健康/轻/中/重/死亡）", t_bleach_grade,
                 requires=["bleach_classify"], outputs=["level", "severity", "needsReview"]),
        ToolSpec("cots_detect", "长棘海星专项检测", t_cots_detect, requires=["segment_cover"],
                 optional=True, outputs=["count", "points", "risk"]),
        ToolSpec("species_identify", "属→种识别", t_species_identify, requires=["segment_cover"],
                 outputs=["top1", "top5", "level"]),
        ToolSpec("point_bind", "经纬度→点位绑定", t_point_bind, outputs=["bound", "site"]),
        ToolSpec("memory_recall", "同点位历史召回", t_memory_recall, optional=True),
        ToolSpec("thermal_stress", "气候热压力与韧性", t_thermal_stress,
                 requires=["point_bind"], outputs=["forecast", "resilience"]),
        ToolSpec("kb_retrieve", "国标知识检索", t_kb_retrieve, requires=["bleach_classify"],
                 outputs=["hits", "citations"]),
        ToolSpec("gb_grade", "GB/T 45025 三级评估", t_gb_grade,
                 requires=["segment_cover", "bleach_classify"], outputs=["threeLevelAssessment"]),
        ToolSpec("priority_rank", "投放优先级打分", t_priority_rank,
                 requires=["bleach_classify"], outputs=["score", "label", "factors"]),
        ToolSpec("alert_dispatch", "阈值告警", t_alert_dispatch, requires=["bleach_classify"],
                 outputs=["alerts"]),
        ToolSpec("review_ticket", "复核工单判定", t_review_ticket, requires=["bleach_classify"],
                 optional=True),
        ToolSpec("report_generate", "中英报告生成", t_report_generate,
                 requires=["segment_cover"], optional=True),
    ]
