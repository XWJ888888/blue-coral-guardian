#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
agent.reflection —— ⑩ 结果校验与自反思校正
=============================================
每轮研判结束后，Agent 独立跑一遍「事后审计」，四类检查：

  1. 完整性：图像/点位/传感器/天气数据是否齐；缺什么、对结论影响多大。
  2. 置信度：白化判读置信度、主副模型共识、种级证据等级、国标可评估指标数。
  3. 逻辑一致性：结论与指标是否自相矛盾（例：判"白化"但白化占比 0%；
     判"健康"但白化占比 30%；优先级高但各因子都低）。
  4. 历史基线：与同点位近 30 次研判的均分比对，偏离过大就提示"结论异常"。

产出：
  {"passed", "score", "issues":[{level,code,msg}], "actions":[{type,msg}],
   "confidence": 0-1, "baseline": {...}}

错误案例与人工修正结果另存样本库（`samples` 表），供后续权重与提示词迭代。
"""
from __future__ import annotations

from . import config, memory


def _issue(level: str, code: str, msg: str) -> dict:
    return {"level": level, "code": code, "msg": msg}


def audit(ctx: dict) -> dict:
    issues: list[dict] = []
    actions: list[dict] = []

    q = ctx.get("quality_gate") or {}
    cover = (ctx.get("segment_cover") or {}).get("cover") or {}
    bl = ctx.get("bleach_classify") or {}
    sp = ctx.get("species_identify") or {}
    pb = ctx.get("point_bind") or {}
    th = ctx.get("thermal_stress") or {}
    gb = ctx.get("gb_grade") or {}
    pri = ctx.get("priority_rank") or {}
    sensor = ctx.get("sensor") or {}

    # ---------- 1. 完整性 ----------
    if q.get("usable") is False:
        issues.append(_issue("error", "IMAGE_UNUSABLE", "拍摄质量不达标，结论不宜直接采信"))
        actions.append({"type": "review", "msg": "转人工复核：建议重拍（靠近珊瑚、稳定对焦、补光）"})
    if not cover:
        if ctx.get("image") is None:
            issues.append(_issue("info", "NO_COVER", "本轮为环境数据通道，未做图像覆盖率计算"))
        else:
            issues.append(_issue("error", "NO_COVER", "缺少覆盖率结果"))
    if not pb.get("bound"):
        issues.append(_issue("warn", "NO_POINT", pb.get("note") or "未绑定监测点位"))
        actions.append({"type": "degrade", "msg": "区域预测与修复优先级降级：仅同批次内部可比，报告标注'无点位数据'"})
    if not sensor and not (th.get("forecast") or {}).get("dhwMax"):
        issues.append(_issue("warn", "NO_THERMAL", "既无点位热压力序列也无现场传感器数据"))
    cov = (sensor.get("coverage") or {}).get("completeness")
    if isinstance(cov, (int, float)) and cov < 0.8:
        issues.append(_issue("warn", "SENSOR_SPARSE", f"传感器时序完整度 {cov:.0%} < 80%"))

    # ---------- 2. 置信度 ----------
    bconf = float(bl.get("confidence") or 0)
    if bl and bconf < config.BLEACH_REVIEW:
        issues.append(_issue("error", "BLEACH_LOWCONF", f"白化判读置信度 {bconf:.0%} 偏低"))
        actions.append({"type": "review", "msg": "白化结论转人工复核（APP 原有复核页面）"})
    cons = bl.get("consensus") or {}
    if cons and cons.get("severity") == "review":
        issues.append(_issue("warn", "MODEL_DISAGREE", cons.get("reason") or "主副模型分歧"))
    if sp:
        if sp.get("level") == "genus":
            issues.append(_issue("warn", "SPECIES_UNRESOLVED", "种级证据不足，仅给出属级结论"))
            actions.append({"type": "review", "msg": "补充拍摄珊瑚骨骼细节/群体形态后可再判种"})
        elif sp.get("level") == "species_low":
            issues.append(_issue("warn", "SPECIES_LOWCONF",
                                 f"种级候选置信度 {(sp.get('top1') or {}).get('confidence')}"))
            actions.append({"type": "review", "msg": "种级候选待人工确认（附候选清单）"})
    tla = ((gb.get("threeLevelAssessment") or {}).get("levels") or {}).get("indicator") or {}
    if gb and tla.get("assessableCount", 0) < 3:
        issues.append(_issue("warn", "GB_FEW_INDICATORS",
                             f"国标仅 {tla.get('assessableCount')}/{tla.get('totalCount')} 项可评估"))

    # ---------- 3. 逻辑一致性 ----------
    lab = (bl.get("label") or "").lower()
    ratio = float(cover.get("bleachingShareOfCoral") or 0)
    if lab == "bleached" and ratio == 0 and (cover.get("coralTotalPct") or 0) > 0.05:
        issues.append(_issue("warn", "LOGIC_BLEACH_VS_COVER",
                             "判为白化但分割白化占比为 0：可能为全图色调判读，非局部白化"))
        actions.append({"type": "note", "msg": "报告中注明白化依据为图像整体判读，非像素级占比"})
    if lab == "healthy" and ratio > 0.3:
        issues.append(_issue("warn", "LOGIC_HEALTHY_VS_COVER",
                             f"判为健康但白化像素占比 {ratio:.0%}，两者冲突"))
    dead = float(cover.get("deadPct") or 0)
    if lab == "healthy" and dead > 0.3:
        issues.append(_issue("warn", "LOGIC_HEALTHY_VS_DEAD", f"判为健康但死亡占比 {dead:.0%}"))
    if pri.get("available") and pri.get("score") is not None:
        f = pri.get("factors") or {}
        highs = [k for k, v in f.items() if isinstance(v, dict) and (v.get("score") or 0) >= 70]
        if pri["label"] == "低" and len(highs) >= 2:
            issues.append(_issue("warn", "LOGIC_PRIORITY",
                                 f"优先级判低但有多个因子偏高（{highs}），检查权重与缺省值"))
        if any(v.get("score") is None for v in f.values()):
            issues.append(_issue("info", "PRIORITY_MISSING_FACTOR",
                                 "部分优先级因子缺数据，已按可用因子重新归一"))

    # ---------- 4. 历史基线 ----------
    point_id = ctx.get("pointId") or "unbound"
    pc = (ctx.get("memory_recall") or {}).get("pointContext") or {}
    base = pc.get("baselineScore")
    cur = pri.get("score")
    baseline_info = {"baselineScore": base, "currentScore": cur}
    if isinstance(base, (int, float)) and isinstance(cur, (int, float)):
        delta = cur - base
        baseline_info["delta"] = round(delta, 1)
        if abs(delta) >= 30:
            issues.append(_issue("warn", "BASELINE_SHIFT",
                                 f"本次优先级 {cur} 与同点位历史均分 {base} 相差 {delta:+.1f}，"
                                 f"建议核对输入是否为同一礁段/同一拍摄条件"))
            actions.append({"type": "sample", "msg": "异常结论已入样本库，供权重迭代"})

    # ---------- 汇总 ----------
    errs = [i for i in issues if i["level"] == "error"]
    warns = [i for i in issues if i["level"] == "warn"]
    conf = 1.0 - 0.18 * len(errs) - 0.06 * len(warns)
    conf = max(0.05, min(1.0, conf))
    passed = not errs and len(warns) <= 3
    return {
        "passed": passed,
        "confidence": round(conf, 2),
        "issueCount": {"error": len(errs), "warn": len(warns), "info": len(issues) - len(errs) - len(warns)},
        "issues": issues, "actions": actions, "baseline": baseline_info,
        "verdict": ("通过（可用于管护决策）" if passed and conf >= 0.75 else
                    "有条件通过（需人工复核部分结论）" if passed else
                    "未通过（关键结论不可直接采信）"),
    }


def record_samples(analysis_id: str, point_id: str, ctx: dict, audit_result: dict) -> list[str]:
    """把错误案例与异常结论写入样本库（⑩ 的"用于后续迭代"）。"""
    ids = []
    bad = [i for i in audit_result.get("issues", []) if i["level"] in ("error", "warn")]
    if not bad:
        return ids
    payload = {
        "issues": bad,
        "cover": (ctx.get("segment_cover") or {}).get("cover"),
        "bleaching": {k: (ctx.get("bleach_classify") or {}).get(k) for k in ("label", "confidence")},
        "species": ((ctx.get("species_identify") or {}).get("top1") or {}).get("scientificName"),
        "priority": (ctx.get("priority_rank") or {}).get("score"),
    }
    ids.append(memory.add_sample(analysis_id, point_id, "audit_issue", payload,
                                 note="自反思发现的异常/低置信结论"))
    return ids
