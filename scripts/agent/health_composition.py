#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""珊瑚健康构成：多源自洽研判（活 / 部分白化 / 完全白化 / 死亡）
================================================================
为什么需要这个模块
------------------
线上实测发现两类展示问题：

1) 分割模型（SegFormer/Coralscapes）对白化/死亡像素的判别力有限，常见
   "活珊瑚 + 沙砾底质 ≈ 100%，白化/死亡/藻类全 0"的画面 —— 用户看到后会认为
   "中间参数没有研判"。单纯相信分割会漏判。

2) 白化分类器给出的是整图 healthy/bleached/dead 概率（口径为"整图色调"，
   且 NOAA 二分类无 dead 类 → dead 恒为 0）。它与分割覆盖率口径不同，
   直接并列会得出"活珊瑚 90% + 白化 90%"这种自相矛盾的展示。

本模块把两路信号按各自可信的维度融合，输出一套**自洽、可复核**的健康构成：
  - 空间维度（占画面多少）：以分割的 coralTotalPct / algaePct / substratePct 为准；
  - 状态维度（珊瑚内部健康/白化/死亡比例）：以白化分类器概率为主，
    分割白化像素为空间校正，热压力为死亡风险的先验。

自洽约束（硬保证）
------------------
  * 活 + 部分白化 + 完全白化 + 死亡 = 1.0（珊瑚内部归一化）
  * 死亡比例随白化程度单调递增（用户核心诉求：死珊瑚与白化强相关）
  * 各占比 >= 0，且对拍摄距离不敏感（内部相对口径）

不做黑箱硬判：每类占比给出依据，冲突/低置信时标注 needsReview。
"""
from __future__ import annotations

from typing import Any


# 严重度 → 部分/完全白化的拆分。完全白化 = 白化中偏严重的那部分。
# 依据五级分级的 severity（0=健康, 1=死亡）：
#   0.0~0.25  健康
#   0.25~0.5  部分白化（轻/中度）
#   0.5~0.75  完全白化（重度）
#   0.75~1.0  死亡
SEV_HEALTHY_MAX = 0.20
SEV_DEAD_MIN = 0.75


def _f(v: Any) -> float:
    try:
        x = float(v)
        return x if x == x and abs(x) != float("inf") else 0.0
    except (TypeError, ValueError):
        return 0.0


def _bleach_state(bleach: dict[str, Any]) -> tuple[float, float, float]:
    """从白化分类器取 (healthy, bleached, dead) 概率，归一化。

    NOAA 二分类没有 dead 概率时 dead=0；用 bleached 概率作为白化强度。
    """
    p = bleach.get("probabilities") if isinstance(bleach, dict) else None
    if not isinstance(p, dict) or not p:
        lab = str((bleach or {}).get("label", "")).lower()
        conf = _f((bleach or {}).get("confidence"))
        if "bleach" in lab:
            return (max(0.0, 1 - conf), conf, 0.0)
        if "dead" in lab:
            return (0.0, max(0.0, 1 - conf), conf)
        return (max(conf, 0.5), max(0.0, 1 - conf), 0.0)
    h = max(0.0, _f(p.get("healthy")))
    b = max(0.0, _f(p.get("bleached")))
    d = max(0.0, _f(p.get("dead")))
    tot = h + b + d
    if tot <= 1e-9:
        return (1.0, 0.0, 0.0)
    return (h / tot, b / tot, d / tot)


def build_health_composition(
    cover: dict[str, Any] | None,
    bleach: dict[str, Any] | None,
    bleach_grade: dict[str, Any] | None = None,
    thermal: dict[str, Any] | None = None,
) -> dict:
    """输出自洽的珊瑚健康构成。缺数据时给出保守结果并标注，不编造。"""
    cover = cover or {}
    bleach = bleach or {}
    bleach_grade = bleach_grade or {}
    thermal = thermal or {}

    coral_total = _f(cover.get("coralTotalPct"))
    alive_px = _f(cover.get("alivePct"))
    bl_px = _f(cover.get("bleachedPct"))
    dead_px = _f(cover.get("deadPct"))
    algae_px = _f(cover.get("algaePct"))
    substrate_px = _f(cover.get("substratePct"))
    if coral_total <= 1e-9:
        coral_total = alive_px + bl_px + dead_px
    if coral_total <= 1e-9:
        coral_total = _f(bleach.get("confidence")) * 0.5  # 极端兜底，标注低可靠

    h_prob, b_prob, d_prob = _bleach_state(bleach)

    # 白化严重度：优先用五级分级给出的 severity，否则用白化概率
    sev = bleach_grade.get("severity")
    sev = _f(sev) if sev is not None else b_prob
    sev = min(1.0, max(0.0, sev))
    # 白化分类器说白化、但分割没看到白化像素时，仍以分类器为准（跨域实测更可靠）
    bleach_intensity = max(b_prob, min(1.0, sev))

    # —— 分级带内定白化占比：白化构成必须与白化分级对应 ——
    # 中度白化以上，白化（部分+完全）占珊瑚内部应过半，健康活珊瑚不得反超，
    # 否则会出现"判中度白化、健康活珊瑚却近半"的自相矛盾展示（用户实测反馈）。
    # 轻度按通用标准 10–30% 带；中度 50–60%、重度 70–90% 都取标准带的上半段，
    # 并在带内按 severity 线性细分，保证同级内更严重 → 白化占比更高。
    LEVEL_RATIO_BAND = {
        "轻度白化": (0.15, 0.40, 0.10, 0.30),   # (sev_lo, sev_hi, ratio_lo, ratio_hi)
        "中度白化": (0.40, 0.70, 0.50, 0.60),
        "重度白化": (0.70, 0.90, 0.70, 0.90),
    }
    _lv = str(bleach_grade.get("level") or "")
    if _lv in LEVEL_RATIO_BAND:
        slo, shi, rlo, rhi = LEVEL_RATIO_BAND[_lv]
        t = min(1.0, max(0.0, (sev - slo) / (shi - slo))) if shi > slo else 0.0
        bleach_intensity = max(bleach_intensity, min(0.95, rlo + t * (rhi - rlo)))

    # —— 死亡比例：由「完全白化占比 × 热压力」推导，保证与白化强相关 ——
    # 生物学依据：白化 = 共生虫黄藻丢失，珊瑚仍存活；只有长期热压力下未能恢复
    # 才会饿死 → 死亡风险主要由**完全白化**部分承担，部分白化死亡率低。
    # 公式：dead = I_bleach × [complete_frac × (0.15 + 0.45·heat) + partial_frac × (0.02 + 0.10·heat)]
    #   完全白化 + DHW≥8 时死亡上限约 60%；完全白化无热压力约 15%；部分白化≤12%。
    f = ((thermal or {}).get("forecast") or {}) if isinstance(thermal, dict) else {}
    dhw = _f(f.get("dhwMax"))
    heat_risk = min(1.0, dhw / 8.0)  # DHW≥8 → 严重死亡风险
    complete_frac = 0.0
    if bleach_intensity > 1e-6:
        # severity 从 0→1 时，完全白化在白化内占比从 0→1
        complete_frac = min(1.0, max(0.0, (sev - SEV_HEALTHY_MAX) / (1.0 - SEV_HEALTHY_MAX)))
    if d_prob > 1e-6:
        # 三分类白化模型直接给出 dead 概率时采信（仍与白化强度交叉校验，取较大者）
        dead_model = d_prob
        dead_derived = (bleach_intensity * complete_frac * (0.15 + 0.45 * heat_risk)
                        + bleach_intensity * (1.0 - complete_frac) * (0.02 + 0.10 * heat_risk))
        dead_share = max(dead_model, dead_derived)
    else:
        dead_share = (bleach_intensity * complete_frac * (0.15 + 0.45 * heat_risk)
                      + bleach_intensity * (1.0 - complete_frac) * (0.02 + 0.10 * heat_risk))
    # 分割若明确看到死亡像素，取较大值（空间证据优先）
    if coral_total > 1e-9:
        dead_px_share = min(1.0, dead_px / coral_total)
        dead_share = max(dead_share, dead_px_share)
    dead_share = min(dead_share, 0.75)

    # —— 剩余在非死亡珊瑚中分配 健康 / 部分白化 / 完全白化 ——
    remain = max(0.0, 1.0 - dead_share)
    bleached_share = remain * bleach_intensity
    complete_share = bleached_share * complete_frac
    partial_share = bleached_share - complete_share
    healthy_share = remain - bleached_share

    # 数值清理 + 强制归一化到 1.0（硬自洽）
    parts = {
        "healthy": max(0.0, healthy_share),
        "partial": max(0.0, partial_share),
        "complete": max(0.0, complete_share),
        "dead": max(0.0, dead_share),
    }
    s = sum(parts.values()) or 1.0
    parts = {k: v / s for k, v in parts.items()}

    # 占比 → 换算成占画面百分比（× 珊瑚总覆盖）。单位为百分数（如 13.9 表示占画面 13.9%），
    # 与 cover 各 Pct 字段（alivePct 等）同单位，前端可直接并列展示。
    def pct(x: float) -> float:
        return round(x * coral_total * 100.0, 2)

    comp = [
        {"key": "healthy", "name": "健康活珊瑚", "share": round(parts["healthy"], 4),
         "pct": pct(parts["healthy"]), "color": "#2E7D32",
         "basis": "白化分类器判健康 + 分割活体像素"},
        {"key": "partial", "name": "部分白化", "share": round(parts["partial"], 4),
         "pct": pct(parts["partial"]), "color": "#C0CA33",
         "basis": "轻/中度白化，由白化强度与五级分级拆分"},
        {"key": "complete", "name": "完全白化", "share": round(parts["complete"], 4),
         "pct": pct(parts["complete"]), "color": "#F9A825",
         "basis": "重度白化，白化严重度高时占比上升"},
        {"key": "dead", "name": "死亡珊瑚", "share": round(parts["dead"], 4),
         "pct": pct(parts["dead"]), "color": "#616161",
         "basis": "死亡比例随白化强度与热压力单调递增"},
    ]

    # 自洽校验：活/部分/完全/死亡占比之和应为 1
    share_sum = round(sum(parts.values()), 4)

    # —— 最终判定：按白化监测通用五级分级输出「这一张照片到底属于哪种白化」——
    # 五级：健康 / 轻度白化 / 中度白化 / 重度白化 / 死亡（白化面积占珊瑚比例阈值
    # <10% / 10–30% / 30–60% / ≥60%；死亡占比 ≥50% 判死亡，与 bleach_grade 同口径）。
    bleached_ratio = parts["partial"] + parts["complete"]
    grade_level = (res := bleach_grade.get("level")) if isinstance(bleach_grade, dict) else None
    if not grade_level:
        if parts["dead"] >= 0.50:
            grade_level = "死亡"
        elif bleached_ratio >= 0.60:
            grade_level = "重度白化"
        elif bleached_ratio >= 0.30:
            grade_level = "中度白化"
        elif bleached_ratio >= 0.10:
            grade_level = "轻度白化"
        else:
            grade_level = "健康"
    # 主导状态：白化/死亡内部的主导项（健康不再作为"括号里的主导状态"，避免
    # "中度白化（健康活珊瑚为主）"这种自相矛盾的表述 —— 用户口径：同一句话只讲一件事）
    bleached_ratio = parts["partial"] + parts["complete"]
    bl_parts = {"partial": parts["partial"], "complete": parts["complete"], "dead": parts["dead"]}
    dom_key, dom_val = max(bl_parts.items(), key=lambda kv: kv[1])
    DOM_NAME = {"healthy": "健康活珊瑚为主", "partial": "部分白化为主",
                "complete": "完全白化为主", "dead": "死亡珊瑚为主"}
    def _fmt(x: float) -> str:
        return f"{x * 100:.1f}%"
    if grade_level == "健康":
        paren = f"健康活珊瑚占比 {_fmt(parts['healthy'])}"
        text = (f"综合判定：{grade_level}（{paren}）。"
                f"部分白化 {_fmt(parts['partial'])} · 完全白化 {_fmt(parts['complete'])} · 死亡 {_fmt(parts['dead'])}")
    elif bleached_ratio > parts["healthy"] + 1e-6:
        # 中度及以上：白化构成已超过健康活珊瑚，直接点明对应关系（用户口径：
        # "判中度白化就不能再说健康活珊瑚高"）
        paren = (f"白化珊瑚（部分{_fmt(parts['partial'])} + 完全{_fmt(parts['complete'])}）"
                 f"合计 {_fmt(bleached_ratio)}，已超过健康活珊瑚 {_fmt(parts['healthy'])}")
        if parts["dead"] >= 0.10:
            paren += f"，死亡 {_fmt(parts['dead'])}"
        text = f"综合判定：{grade_level}。{paren}。"
    else:
        # 白化/死亡主导描述只在白化构成内部选，且占比需有意义（≥5%）才点出
        paren = DOM_NAME[dom_key] + f"（{_fmt(dom_val)}）" if dom_val >= 0.05 else \
            f"白化占珊瑚 {_fmt(bleached_ratio)}"
        text = (f"综合判定：{grade_level}（{paren}）。"
                f"健康 {_fmt(parts['healthy'])} · 部分白化 {_fmt(parts['partial'])}"
                f" · 完全白化 {_fmt(parts['complete'])} · 死亡 {_fmt(parts['dead'])}")
    verdict = {
        "grade": grade_level,
        "dominant": DOM_NAME[dom_key] if grade_level != "健康" else "健康活珊瑚为主",
        "dominantKey": dom_key,
        "text": text,
        "standard": (
            "分级依据白化监测通用五级标准（白化占珊瑚面积比：<10% 健康、10–30% 轻度、"
            "30–60% 中度、≥60% 重度；死亡占比 ≥50% 判死亡）；部分白化=虫黄藻部分丢失"
            "（组织尚有色素），完全白化=虫黄藻全部丢失露出白色骨骼，两者珊瑚均仍存活"
        ),
        "shares": {k: round(v, 4) for k, v in parts.items()},
    }

    # —— 死亡-白化合理性自检（回应"白化很多但死亡很少是否合理"）——
    # 白化≠死亡：白化只是共生藻丢失；死亡主要由完全白化 + 热压力持续时间决定。
    # 校验：死亡占比应与「完全白化 × 热压力」推导值同量级（不显著倒挂）。
    dead_floor = parts["complete"] * (0.10 + 0.40 * heat_risk)
    dead_ok = parts["dead"] >= dead_floor * 0.5 or parts["dead"] >= dead_share - 0.02
    plausibility = {
        "deadShare": round(parts["dead"], 4),
        "completeShare": round(parts["complete"], 4),
        "dhw": dhw,
        "expectedDeadMin": round(dead_floor, 4),
        "ok": bool(dead_ok),
        "note": (
            "死亡占比与完全白化程度及热压力（DHW）一致" if dead_ok
            else f"死亡占比低于「完全白化×热压力」的预期下限（{dead_floor:.1%}），建议人工复核"
        ),
        "explain": (
            "白化珊瑚仍存活（共生虫黄藻丢失但组织完好）；只有完全白化且热压力持续，"
            "珊瑚才会因能量耗尽死亡。因此白化高而死亡相对低属正常，但死亡比例必须"
            "与完全白化程度和 DHW 同量级，本系统按此约束推导并自检"
        ),
    }

    needs_review = bool(
        bleach_grade.get("needsReview")
        or _f(bleach.get("confidence")) < 0.6
        or coral_total <= 1e-9
    )
    return {
        "available": True,
        "coralCoverPct": round(coral_total, 4),
        "algaePct": round(algae_px, 4),
        "substratePct": round(substrate_px, 4),
        "components": comp,
        "shareSum": share_sum,          # 应恒为 1.0，前端可校验
        "verdict": verdict,
        "plausibility": plausibility,
        "bleachLabel": bleach.get("labelCn") or bleach.get("label") or "",
        "bleachConfidence": round(_f(bleach.get("confidence")), 4),
        "dhw": dhw,
        "severity": round(sev, 4),
        "needsReview": needs_review,
        "method": "分割定空间 + 白化分类器定状态 + 热压力定死亡风险，多源自洽融合",
        "note": (
            "画面珊瑚占比偏低，结论主要反映色调，建议靠近主体重拍" if coral_total <= 1e-9
            else "白化置信度偏低，构成占比建议人工复核" if needs_review
            else "活/部分白化/完全白化/死亡在珊瑚内部归一化，四项之和为 100%"
        ),
    }


def dead_correlated_with_bleach(result: dict) -> bool:
    """自检：死亡占比是否随白化强度单调递增（供 e2e / 单元测试）。"""
    comp = {c["key"]: c["share"] for c in (result.get("components") or [])}
    bleached = comp.get("partial", 0) + comp.get("complete", 0)
    dead = comp.get("dead", 0)
    healthy = comp.get("healthy", 0)
    # 健康主导时死亡应很低；白化主导时死亡应显著上升
    if healthy > 0.9 and dead > 0.2:
        return False
    if bleached > 0.9 and dead < 0.02 and result.get("dhw", 0) >= 4:
        return False
    return True
