#!/usr/bin/env python
"""
国标研判适配层 —— GB/T 45025-2024（深度优化版）
====================================================================
《珊瑚礁生态修复监测和效果评估技术指南》(GB/T 45025-2024)
2024-12-31 发布，2025-04-01 实施，自然资源部三海洋所牵头。

【定位 —— 必须说清楚，避免误用】
  AI 白化/覆盖率/属种识别 = **代替人眼读图的新手段**，
  只负责「把照片里的珊瑚读成数字」这一步。
  国标的完整专业流程（基线调查 → 站位布设 → 指标测算 → 三级评估
  → 效果判定 → 适应性管理）仍须逐步执行，AI 不替代其中任何专业判断。

【本模块提供什么】
  1. workflow()            —— 国标 6 步研判流程，每步标明 AI/人工职责、输入输出、产出物。
  2. collect_indicators()  —— 把 AI 输出整理成国标基本指标观测表（AI 可读 vs 须人工）。
  3. three_level_assessment() —— 指标级→站位级→修复区级，且对每个 AI 可读指标逐项算恢复率/修复率。
  4. climate_resilience()  —— 气候韧性：DHW/BAA/热浪天数/海温异常 → 胁迫等级 → 恢复潜力修正。
  5. restoration_priority()—— 白化率+死亡率+覆盖缺口+气候胁迫多维打分 → 修复优先级 + 理由。
  6. associate_benthos()   —— 珊瑚属→常见伴生底栖生物知识关联（知识库，非图像识别）。
  7. assess_gb()           —— 以上全部的总入口（向后兼容原返回字段）。

【能力边界 —— 诚实声明】
  · 单张照片 ≠ 一个站位；站位/样带布设、多时相调查不在 AI 能力内。
  · 恢复率/修复率需要「目标值」与「修复前基线」，缺数据如实标注不可评估。
  · 气候韧性用 NOAA CRW 热压力作胁迫背景，纳入恢复潜力修正，不替代国标指标。
  · 本模块是决策支持的条理化封装，不声称通过国标认证。
"""
from __future__ import annotations

from typing import Any

# ---------------------------------------------------------------- 国标基本指标
# GB/T 45025-2024 规定的基本项（+ 按措施增选项）。
# readable_by_ai: AI 能否从单张水下照片直接读数（不夸张，保守标注）。
GB_INDICATORS = [
    {"key": "coralSpeciesCount", "zh": "造礁珊瑚种类数", "en": "Reef-building coral species richness",
     "unit": "种", "readable_by_ai": "partial", "direction": "up",
     "note": "AI 可给出属级(34属)候选，种级与最终种类数须分类学专家复核"},
    {"key": "coralCover", "zh": "造礁珊瑚覆盖率", "en": "Reef-building coral cover",
     "unit": "%", "readable_by_ai": "yes", "direction": "up",
     "note": "AI 分割可直接测算（活/白化/死亡分列）"},
    {"key": "bleachingRate", "zh": "白化率", "en": "Bleaching rate",
     "unit": "%", "readable_by_ai": "yes", "direction": "down",
     "note": "白化珊瑚占造礁珊瑚的比例，AI 可测（口径见下）"},
    {"key": "mortalityRate", "zh": "死亡率", "en": "Mortality rate",
     "unit": "%", "readable_by_ai": "yes", "direction": "down",
     "note": "死亡珊瑚占造礁珊瑚比例，AI 可测"},
    {"key": "diseaseRate", "zh": "发病率", "en": "Disease prevalence",
     "unit": "%", "readable_by_ai": "no", "direction": "down",
     "note": "需现场病害调查，AI 当前不判病害"},
    {"key": "macroalgaeCover", "zh": "大型藻类覆盖率", "en": "Macroalgae cover",
     "unit": "%", "readable_by_ai": "yes", "direction": "down",
     "note": "AI 分割可直接测算"},
    {"key": "recruitment", "zh": "硬珊瑚补充量", "en": "Hard coral recruitment",
     "unit": "ind./m²", "readable_by_ai": "no", "direction": "up",
     "note": "需样方统计幼体密度，AI 当前不判"},
    {"key": "fishDensity", "zh": "礁栖鱼类种类组成及密度", "en": "Reef fish composition & density",
     "unit": "种/ind.", "readable_by_ai": "no", "direction": "up",
     "note": "按措施增选项；本项目不做鱼类识别，仅提供珊瑚属的伴生生物知识关联"},
]

# 白化口径：三分类 dead 归入「非健康」，与本项目实测口径对齐（50%→86.7%的修复）
HEALTHY = {"healthy", "coral", "CORAL", "健康"}
NON_HEALTHY = {"bleached", "dead", "CORAL_BL", "白化", "死亡", "半白化"}


def _pct(x) -> float:
    """兼容 0-1 与 0-100 两种覆盖率表示，统一返回 0-100。"""
    try:
        v = float(x)
    except (TypeError, ValueError):
        return 0.0
    return v * 100 if v <= 1.0 else v


def _norm_label(s) -> str:
    s = str(s or "").strip().lower()
    if s in {x.lower() for x in HEALTHY}:
        return "healthy"
    if s in {x.lower() for x in NON_HEALTHY}:
        return "non_healthy"
    return s


# ---------------------------------------------------------------- 国标 6 步流程
def workflow() -> dict:
    """国标研判完整流程：每步标明 AI 做什么、人做什么、输入输出与产出物。

    这是「识别白化只是用新手段代替人眼，专业步骤仍要一步步做」的条理化表达。
    """
    steps = [
        {"no": 1, "zh": "基线调查与资料收集", "en": "Baseline survey & data collection",
         "owner": "human", "aiRole": "AI 可快速批量读取历史/新拍照片，形成初步指标底表",
         "input": "历史监测资料、修复前照片、工程设计方案",
         "output": "修复前基线值（覆盖率/种类/白化率等）",
         "standardRef": "GB/T 45025-2024 第 5 章"},
        {"no": 2, "zh": "站位与样带布设", "en": "Station & transect design",
         "owner": "human", "aiRole": "AI 不参与（单张照片不构成站位）",
         "input": "修复区/对照区/参照生态系统边界",
         "output": "站位坐标、样带方向、重复数",
         "standardRef": "GB/T 45025-2024 第 6 章"},
        {"no": 3, "zh": "指标测算", "en": "Indicator measurement",
         "owner": "hybrid", "aiRole": "AI 从照片测算覆盖率/白化率/死亡率/藻类覆盖率，给出属级候选",
         "input": "标准化水下照片 + 站位信息",
         "output": "基本指标观测表（AI 可读项自动、人工项现场补）",
         "standardRef": "GB/T 45025-2024 第 7 章"},
        {"no": 4, "zh": "三级效果评估", "en": "Three-level effectiveness assessment",
         "owner": "hybrid", "aiRole": "AI 提供指标级恢复率/修复率计算，站位级与修复区级须聚合人工数据",
         "input": "指标观测值 + 目标值 + 修复前基线",
         "output": "指标级→站位级→修复区级评估结果",
         "standardRef": "GB/T 45025-2024 第 8 章"},
        {"no": 5, "zh": "效果等级判定", "en": "Effect grade determination",
         "owner": "human", "aiRole": "AI 给出条理化分档建议，最终等级须专家按标准判定",
         "input": "三级评估结果 + 参照生态系统对比",
         "output": "恢复良好/部分恢复/恢复不足/效果差",
         "standardRef": "GB/T 45025-2024 第 8 章"},
        {"no": 6, "zh": "适应性管理", "en": "Adaptive management",
         "owner": "human", "aiRole": "AI 结合气候韧性提示胁迫源与紧迫度，辅助决策",
         "input": "效果等级 + 气候胁迫背景 + 现场核查",
         "output": "保留/调整/修改修复方案的决策建议",
         "standardRef": "GB/T 45025-2024 第 9 章"},
    ]
    return {
        "standard": "GB/T 45025-2024",
        "title": "珊瑚礁生态修复监测和效果评估 · 研判流程",
        "roleStatement": (
            "AI 识别仅代替人眼读取水下照片中的珊瑚信息（白化/覆盖/属种候选）；"
            "站位布设、多时相监测、病害与补充量调查、三级效果评估、等级判定"
            "仍须由专业人员按标准逐步完成。本结果是条理化决策支持，非国标认证结论。"),
        "steps": steps,
        "aiSteps": [s["no"] for s in steps if s["owner"] in ("ai", "hybrid")],
        "humanSteps": [s["no"] for s in steps if s["owner"] in ("human", "hybrid")],
    }


def collect_indicators(cover: dict, bleaching: dict | None = None,
                       coral_region: dict | None = None) -> dict:
    """把 AI 输出整理成国标指标观测表，标注可读性来源。"""
    cover = cover or {}
    bleaching = bleaching or {}
    coral_region = coral_region or {}
    alive = _pct(cover.get("alivePct"))
    bleached = _pct(cover.get("bleachedPct"))
    dead = _pct(cover.get("deadPct"))
    algae = _pct(cover.get("algaePct"))
    coral_total = alive + bleached + dead
    if cover.get("coralTotalPct"):
        coral_total = _pct(cover.get("coralTotalPct"))

    bl_label = bleaching.get("labelCn") or bleaching.get("label") or ""
    top = (coral_region.get("top") or []) if coral_region.get("reliable") is not False else []
    genera = [t.get("genus") for t in top if t.get("genus")]
    genus_count = len(genera)

    obs = {
        "coralCover": {"value": round(alive, 2), "source": "ai_segmentation",
                       "detail": "活造礁珊瑚覆盖率"},
        "bleachingRate": {"value": round(bleached / coral_total * 100, 2) if coral_total else 0.0,
                          "source": "ai_bleaching", "detail": f"白化{bleached:.1f}% / 珊瑚{coral_total:.1f}%",
                          "aiLabel": bl_label, "labelCanonical": _norm_label(bl_label)},
        "mortalityRate": {"value": round(dead / coral_total * 100, 2) if coral_total else 0.0,
                          "source": "ai_segmentation", "detail": f"死亡{dead:.1f}% / 珊瑚{coral_total:.1f}%"},
        "macroalgaeCover": {"value": round(algae, 2), "source": "ai_segmentation", "detail": "大型藻类覆盖率"},
        "coralSpeciesCount": {"value": genus_count, "source": "ai_genus_candidate",
                              "detail": f"AI 属级候选 {genus_count} 属（非种级，须专家复核）",
                              "genera": genera},
        "diseaseRate": {"value": None, "source": "requires_field_survey", "detail": "需现场病害调查"},
        "recruitment": {"value": None, "source": "requires_quadrat", "detail": "需样方统计"},
        "fishDensity": {"value": None, "source": "out_of_scope", "detail": "本项目不做鱼类识别"},
    }
    return {
        "standard": "GB/T 45025-2024",
        "observations": obs,
        "ai_readable_count": sum(1 for i in GB_INDICATORS
                                 if obs[i["key"]]["value"] is not None and i["readable_by_ai"] != "no"),
        "total_indicators": len(GB_INDICATORS),
        "note": "AI 读取的指标仅代替人眼读图；站位布设、多时相调查、病害/补充量须现场完成。",
    }


# ---------------------------------------------------------------- 三级评估
def _recovery_rate(current, target, baseline, direction="up"):
    """目标值对比法算恢复率，统一归一到 0-1（1=完全达标）。

    direction=up   指标越大越好（覆盖率、种类数）：(cur-base)/(target-base)
    direction=down 指标越小越好（白化率、死亡率、藻类）：(base-cur)/(base-target)
    缺数据或目标=基线返回 None。
    """
    if None in (current, target, baseline):
        return None
    try:
        current, target, baseline = float(current), float(target), float(baseline)
    except (TypeError, ValueError):
        return None
    if direction == "down":
        denom = baseline - target
        if abs(denom) < 1e-9:
            return None
        return max(0.0, min(1.0, (baseline - current) / denom))
    denom = target - baseline
    if abs(denom) < 1e-9:
        return None
    return max(0.0, min(1.0, (current - baseline) / denom))


def _improvement_rate(current, baseline, target, direction="up"):
    """时间序列对比法（与恢复率同式，语义为相对修复前的变化达成度）。"""
    return _recovery_rate(current, target, baseline, direction)


def grade_effect(rate: float | None) -> dict:
    """效果等级（条理化分档，非国标原文等级名，需专家按标准最终判定）。"""
    if rate is None:
        return {"zh": "不可评估（缺目标值/基线）", "en": "Not assessable (target/baseline missing)",
                "key": "na", "adaptation": "补充目标值与修复前基线后复评"}
    if rate >= 0.8:
        return {"zh": "恢复良好", "en": "Good recovery", "key": "good",
                "adaptation": "保留现行修复方案，转入常规监测"}
    if rate >= 0.5:
        return {"zh": "部分恢复", "en": "Partial recovery", "key": "partial",
                "adaptation": "保留方案，针对短板指标调整局部措施"}
    if rate >= 0.2:
        return {"zh": "恢复不足", "en": "Insufficient recovery", "key": "insufficient",
                "adaptation": "调整修复方案，排查胁迫源（热压力/敌害/水质）"}
    return {"zh": "修复效果差", "en": "Poor restoration effect", "key": "poor",
            "adaptation": "修改修复方案，重新论证站位与措施"}


def _num_from_target(source: dict | None, key: str):
    if not source or key not in source:
        return None
    v = source[key]
    if isinstance(v, (int, float)):
        return float(v)
    try:
        return _pct(v)
    except (TypeError, ValueError):
        return None


def three_level_assessment(observations: dict, target: dict | None = None,
                           baseline: dict | None = None) -> dict:
    """国标三级评估：指标级（逐项）→ 站位级 → 修复区级。"""
    target = target or {}
    baseline = baseline or {}
    obs = observations.get("observations", {})
    meta = {i["key"]: i for i in GB_INDICATORS}

    # ---- 指标级：对每个 AI 可读且有值、且提供了目标/基线的指标逐项算恢复率 ----
    indicator_results = []
    rates = []
    for key, node in obs.items():
        cur = node.get("value")
        info = meta.get(key, {})
        readable = info.get("readable_by_ai", "no")
        direction = info.get("direction", "up")
        tgt = _num_from_target(target, key)
        base = _num_from_target(baseline, key)
        rr = _recovery_rate(cur, tgt, base, direction)
        ir = _improvement_rate(cur, base, tgt, direction)
        assessable = rr is not None
        if assessable:
            rates.append(rr)
        indicator_results.append({
            "key": key, "zh": info.get("zh", key), "en": info.get("en", key),
            "unit": info.get("unit"), "direction": direction,
            "value": cur, "target": tgt, "baseline": base,
            "readable_by_ai": readable, "source": node.get("source"),
            "recoveryRate": round(rr, 3) if rr is not None else None,
            "improvementRate": round(ir, 3) if ir is not None else None,
            "assessable": assessable,
            "grade": grade_effect(rr)["zh"] if assessable else "不可评估",
        })

    # 综合恢复率 = 可评估指标恢复率的均值（明细全部列出，不隐藏短板）
    overall = sum(rates) / len(rates) if rates else None
    effect = grade_effect(overall)
    weakest = None
    assessable_items = [x for x in indicator_results if x["assessable"]]
    if assessable_items:
        weakest = min(assessable_items, key=lambda x: x["recoveryRate"])

    return {
        "standard": "GB/T 45025-2024 三级评估框架",
        "levels": {
            "indicator": {
                "name": "指标级",
                "items": indicator_results,
                "assessableCount": len(rates),
                "totalCount": len(indicator_results),
                "overallRecoveryRate": round(overall, 3) if overall is not None else None,
                "weakestIndicator": weakest["zh"] if weakest else None,
                "note": "对每个基本指标逐项按方向归一计算（越高越好/越低越好分别处理）。",
            },
            "station": {
                "name": "站位级",
                "note": "需多个站位观测值后按站位聚合；单张照片不构成站位级评估。",
                "available": False,
            },
            "restoration_area": {
                "name": "修复区级",
                "note": "需对照区与参照生态系统数据；AI 单图不可完成。",
                "available": False,
            },
        },
        "effectGrade": effect,
        "adaptation": {"zh": effect["adaptation"], "en": effect["adaptation"]},
        "dataRequirement": "目标值(target)与修复前基线(baseline)由项目监测方案提供，AI 不生成。",
    }


# ---------------------------------------------------------------- 气候韧性
def climate_resilience(climate: dict | None = None) -> dict:
    """气候韧性：NOAA CRW 热压力 → 胁迫等级 → 恢复潜力修正 → 修复紧迫度。

    胁迫因子：DHW（度加热周）、BAA（白化预警等级）、DHW≥4/≥8 天数、海温异常。
    气候胁迫越高，恢复潜力越低、修复紧迫度越高；不替代国标指标。
    """
    c = climate or {}
    if not c or c.get("ok") is False:
        return {
            "available": False,
            "note": "无 NOAA 热压力数据，韧性维度未纳入（不影响图像识别与国标指标测算）。",
            "resilienceHint": "unknown",
            "stressLevel": "unknown",
            "recoveryPotential": "unknown",
            "urgencyModifier": 0.0,
        }
    def _f(x):
        try:
            return float(x) if x is not None else None
        except (TypeError, ValueError):
            return None

    dhw = _f(c.get("dhwMax"))
    baa = c.get("baa", 0)
    try:
        baa = int(baa)
    except (TypeError, ValueError):
        baa = 0
    days4 = _f(c.get("daysDhwGe4"))
    days8 = _f(c.get("daysDhwGe8"))
    anomaly = _f(c.get("anomalyVsOtherYears"))

    # 胁迫评分 0-100：DHW 主导 + BAA + 热浪天数 + 年际异常加权
    parts = []
    if dhw is not None:
        parts.append(min(dhw / 12.0, 1.0) * 45)          # DHW 最高 45 分（12 封顶）
    parts.append(min(baa / 4.0, 1.0) * 25)               # BAA 最高 25 分
    if days4 is not None:
        parts.append(min(days4 / 60.0, 1.0) * 20)        # 热浪天数最高 20 分（60天封顶）
    if anomaly is not None and anomaly > 0:
        parts.append(min(anomaly / 4.0, 1.0) * 10)       # 年际异常最高 10 分
    stress_score = round(sum(parts), 1)

    if stress_score >= 70:
        stress, potential, urgency = "severe", "low", 1.0
    elif stress_score >= 45:
        stress, potential, urgency = "high", "moderate-low", 0.7
    elif stress_score >= 25:
        stress, potential, urgency = "moderate", "moderate", 0.4
    elif stress_score > 0:
        stress, potential, urgency = "low", "high", 0.1
    else:
        stress, potential, urgency = "minimal", "high", 0.0

    return {
        "available": True,
        "dhwMax": dhw,
        "baa": baa,
        "baaLabel": c.get("baaLabel"),
        "daysDhwGe4": days4,
        "daysDhwGe8": days8,
        "hotspotMax": c.get("hotspotMax"),
        "sstMax": c.get("sstMax"),
        "sstAnomalyMax": c.get("sstAnomalyMax"),
        "anomalyNote": c.get("anomalyNote"),
        "peakDate": c.get("peakDate"),
        "verdict": c.get("verdict"),
        "year": c.get("year"),
        "stressScore": stress_score,
        "stressLevel": stress,
        "resilienceHint": stress,
        "recoveryPotential": potential,
        "urgencyModifier": urgency,
        "note": (
            f"DHW={dhw}℃-周、{c.get('baaLabel') or ('BAA '+str(baa))}、"
            f"DHW≥4℃-周 {days4 if days4 is not None else '—'} 天。"
            "热压力越高，自然恢复潜力越低、修复紧迫度越高；作为胁迫背景修正修复优先级，不替代国标指标。"),
        "source": c.get("source", "NOAA Coral Reef Watch (5km product)"),
    }


# ---------------------------------------------------------------- 修复优先级（气候韧性耦合）
def restoration_priority(indicators: dict, resilience: dict,
                         effect_grade: dict | None = None) -> dict:
    """多维修复优先级研判：覆盖缺口 + 白化 + 死亡 + 藻类 + 气候胁迫。

    各项按 0-100 归一化后加权；气候韧性作为放大项（urgencyModifier）。
    这是决策支持打分，不是国标等级替代。
    """
    obs = (indicators or {}).get("observations", {})
    def val(k):
        v = (obs.get(k) or {}).get("value")
        return float(v) if isinstance(v, (int, float)) else 0.0

    cover = val("coralCover")          # 越低越优先
    bleach = val("bleachingRate")      # 越高越优先
    death = val("mortalityRate")       # 越高越优先
    algae = val("macroalgaeCover")     # 越高越优先

    cover_gap = min(max((40.0 - cover) / 40.0, 0.0), 1.0) * 100   # 以 40% 健康覆盖为参照
    bleach_s = min(bleach / 60.0, 1.0) * 100
    death_s = min(death / 30.0, 1.0) * 100
    algae_s = min(algae / 50.0, 1.0) * 100
    r = resilience or {}
    stress = r.get("stressScore", 0) or 0
    modifier = r.get("urgencyModifier", 0) or 0

    base = (cover_gap * 0.35 + bleach_s * 0.30 + death_s * 0.20 + algae_s * 0.15)
    climate_boost = stress * 0.20 * (0.5 + modifier)   # 气候胁迫最多加 ~20 分
    score = round(min(base + climate_boost, 100.0), 1)

    if score >= 70:
        level, zh = "high", "高优先"
    elif score >= 45:
        level, zh = "medium", "中优先"
    elif score >= 25:
        level, zh = "low", "低优先"
    else:
        level, zh = "minimal", "暂不优先"

    reasons = []
    if cover_gap > 50: reasons.append(f"活珊瑚覆盖率偏低（{cover:.1f}%）")
    if bleach > 20: reasons.append(f"白化率偏高（{bleach:.1f}%）")
    if death > 10: reasons.append(f"死亡率偏高（{death:.1f}%）")
    if algae > 25: reasons.append(f"大型藻类偏多（{algae:.1f}%）")
    if stress >= 45: reasons.append(f"气候热压力胁迫等级 {r.get('stressLevel')}")
    if not reasons:
        reasons.append("各项指标处于可控范围，建议转入常规监测")

    return {
        "score": score, "level": level, "label": zh,
        "components": {
            "coralCoverGap": round(cover_gap, 1),
            "bleaching": round(bleach_s, 1),
            "mortality": round(death_s, 1),
            "macroalgae": round(algae_s, 1),
            "climateStress": stress,
            "climateBoost": round(climate_boost, 1),
        },
        "reasons": reasons,
        "climateCoupled": r.get("available", False),
        "disclaimer": "修复优先级为 AI 决策支持打分，须结合站位调查与专家判断按国标确定。",
    }


# ---------------------------------------------------------------- 珊瑚属→伴生底栖生物知识库
GENUS_ASSOCIATIONS = {
    "Acropora": {"form": "分枝状", "zh": "鹿角珊瑚", "associated": ["雀鲷科幼鱼", "蝴蝶鱼", "高蛋白礁鱼育幼场"],
                 "note": "复杂分枝结构为礁鱼幼鱼提供庇护，常形成高生产力热点"},
    "Porites": {"form": "块状/指状", "zh": "滨珊瑚", "associated": ["隆头鱼", "鹦嘴鱼", "海胆"],
                "note": "坚硬骨骼与慢生长特性，为刮食性鱼类提供稳定栖息"},
    "Montipora": {"form": "叶片/桌状", "zh": "表孔珊瑚", "associated": ["雀鲷", "金鳞鱼"],
                  "note": "层状结构形成阴影微生境，聚集小型礁鱼"},
    "Pocillopora": {"form": "分枝状", "zh": "杯形珊瑚", "associated": ["石斑鱼幼鱼", "清洁虾"],
                    "note": "密枝结构庇护幼鱼，并常有共生甲壳类"},
    "Favia": {"form": "块状", "zh": "蜂巢珊瑚", "associated": ["鹦嘴鱼", "海星(敌害)"],
              "note": "块状珊瑚抗浪性强，但易被长棘海星捕食"},
    "Platygyra": {"form": "脑纹块状", "zh": "脑珊瑚", "associated": ["隆头鱼", "蝴蝶鱼"],
                  "note": "脑纹沟回为小型无脊椎动物提供隐蔽"},
    "Millepora": {"form": "片状/分枝", "zh": "火珊瑚", "associated": ["雀鲷", "苔虫"],
                  "note": "具刺细胞，常与耐受性礁鱼伴生"},
    "Heliopora": {"form": "块状/板状", "zh": "苍珊瑚", "associated": ["雀鲷", "蝶鱼"],
                  "note": "蓝珊瑚，骨架致密，为小型礁鱼提供附着基底"},
    "Turbinaria": {"form": "盘状/叶状", "zh": "陀螺珊瑚", "associated": ["雀鲷", "海兔"],
                   "note": "层叠盘状结构形成微生境，常聚集无脊椎动物"},
}
DEFAULT_ASSOC = {"form": "未收录形态", "zh": "", "associated": [],
                 "note": "该属暂未收录伴生生物知识，需参考专门图鉴"}


def associate_benthos(coral_region: dict | None) -> dict:
    """识别到珊瑚属后，关联常见伴生底栖生物（知识库，非识别）。"""
    cr = coral_region or {}
    top = (cr.get("top") or []) if cr.get("reliable") is not False else []
    out = []
    for t in top[:3]:
        genus = str(t.get("genus") or "").strip()
        if not genus:
            continue
        a = GENUS_ASSOCIATIONS.get(genus, DEFAULT_ASSOC)
        out.append({"genus": genus, "confidence": t.get("confidence"), **a})
    return {
        "type": "ecological_knowledge_association",
        "disclaimer": "伴生生物为生态学通识关联，非图像识别结果，不构成鱼类/底栖生物调查结论。",
        "items": out,
    }


# ---------------------------------------------------------------- 汇总
def assess_gb(cover: dict, bleaching: dict | None = None,
              coral_region: dict | None = None, climate: dict | None = None,
              target: dict | None = None, baseline: dict | None = None) -> dict:
    """国标研判总入口：流程 + 指标 + 三级评估 + 气候韧性 + 优先级 + 伴生生物。"""
    ind = collect_indicators(cover, bleaching, coral_region)
    tla = three_level_assessment(ind, target, baseline)
    res = climate_resilience(climate)
    effect = tla.get("effectGrade")
    return {
        "ok": True,
        "standard": "GB/T 45025-2024",
        "standardEn": "Technical guidelines for monitoring and effectiveness evaluation of coral reef ecological restoration",
        "roleStatement": workflow()["roleStatement"],
        "workflow": workflow(),
        "indicators": ind,
        "threeLevelAssessment": tla,
        "climateResilience": res,
        "restorationPriority": restoration_priority(ind, res, effect),
        "benthosAssociation": associate_benthos(coral_region),
    }


def indicators_bilingual() -> list[dict]:
    """国标指标中英对照表（供前端/报告展示）。"""
    return [{"key": i["key"], "zh": i["zh"], "en": i["en"], "unit": i["unit"],
             "readable_by_ai": i["readable_by_ai"], "direction": i["direction"], "note": i["note"]}
            for i in GB_INDICATORS]


if __name__ == "__main__":
    import json
    demo_cover = {"alivePct": 0.35, "bleachedPct": 0.10, "deadPct": 0.05,
                  "algaePct": 0.20, "coralTotalPct": 0.50}
    demo_region = {"reliable": True, "top": [{"genus": "Acropora", "confidence": 0.8}]}
    demo_climate = {"ok": True, "dhwMax": 9.2, "baa": 3, "baaLabel": "白化预警3级",
                    "daysDhwGe4": 42, "daysDhwGe8": 12, "anomalyVsOtherYears": 2.1,
                    "year": 2024, "source": "NOAA CRW"}
    r = assess_gb(demo_cover, {"label": "bleached"}, demo_region, demo_climate,
                  target={"coralCover": 60, "bleachingRate": 10, "mortalityRate": 5},
                  baseline={"coralCover": 20, "bleachingRate": 30, "mortalityRate": 15})
    print(json.dumps(r, ensure_ascii=False, indent=2))
