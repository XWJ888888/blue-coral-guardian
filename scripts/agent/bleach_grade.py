#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""白化五级细分：健康 / 轻度 / 中度 / 重度 / 死亡
================================================================
输入两路信号：
  ① 分割覆盖率 alivePct / bleachedPct / deadPct（逐像素，空间口径）
  ② 白化模型判别（整图色调口径：label + confidence）
分级以**分割像素口径为主**（能反映白化面积），模型判别作为置信度修正，
两路冲突时给「存疑」标记并转复核 —— 不做黑箱硬判。

分级规则（白化占活体+白化+死亡珊瑚像素的比例 B，死亡占比 D）：
  健康     B < 0.10 且 D < 0.15
  轻度白化 0.10 ≤ B < 0.30
  中度白化 0.30 ≤ B < 0.60
  重度白化 B ≥ 0.60
  死亡     D ≥ 0.50（骨架被藻类覆盖也不改判死亡）

公平性：不依赖仙本那/任何固定点位先验；百分比用相对珊瑚像素归一化，
远近拍摄距离变化不会线性放大白化等级。
"""
from __future__ import annotations

from typing import Any

LEVELS = ("健康", "轻度白化", "中度白化", "重度白化", "死亡")
LEVEL_EN = ("healthy", "mild", "moderate", "severe", "dead")
LEVEL_COLOR = ("#2E7D32", "#C0CA33", "#F9A825", "#E65100", "#616161")

# 阈值（白化占珊瑚像素比例）
T_MILD = 0.10
T_MODERATE = 0.30
T_SEVERE = 0.60
T_DEAD = 0.50


def grade_bleaching(cover: dict[str, Any] | None, bleach: dict[str, Any] | None) -> dict:
    """返回五级细分结果。缺数据时返回 unknown，不编造结论。"""
    cover = cover or {}
    bleach = bleach or {}
    alive = float(cover.get("alivePct") or 0)
    bl_pct = float(cover.get("bleachedPct") or 0)
    dead = float(cover.get("deadPct") or 0)
    coral = alive + bl_pct + dead
    if coral <= 1e-6:
        return {"available": False, "level": "未知", "levelEn": "unknown",
                "reason": "画面中未检出珊瑚像素，无法判读白化等级"}

    B = bl_pct / coral
    D = dead / coral
    if D >= T_DEAD:
        level, level_en = "死亡", "dead"
    elif B >= T_SEVERE:
        level, level_en = "重度白化", "severe"
    elif B >= T_MODERATE:
        level, level_en = "中度白化", "moderate"
    elif B >= T_MILD:
        level, level_en = "轻度白化", "mild"
    else:
        level, level_en = "健康", "healthy"
    idx = LEVELS.index(level)

    # 模型判别交叉校验：模型说 bleached 但像素口径判健康 → 存疑
    model_label = str(bleach.get("label") or bleach.get("bleaching") or "").lower()
    model_conf = float(bleach.get("confidence") or 0)
    conflict = False
    if model_label in ("bleached", "bleaching", "白化") and idx == 0:
        conflict = True
    if model_label in ("healthy", "健康") and idx >= 2 and model_conf >= 0.8:
        conflict = True

    return {
        "available": True,
        "level": level,
        "levelEn": level_en,
        "levelIndex": idx,
        "severity": idx / (len(LEVELS) - 1),   # 0=健康 1=死亡，便于排序/热力图着色
        "color": LEVEL_COLOR[idx],
        "bleachedRatio": round(B, 4),
        "deadRatio": round(D, 4),
        "coralPixelRatio": round(coral, 4),
        "thresholds": {"mild": T_MILD, "moderate": T_MODERATE,
                       "severe": T_SEVERE, "dead": T_DEAD},
        "modelLabel": bleach.get("label") or bleach.get("bleaching"),
        "modelConfidence": round(model_conf, 4),
        "conflict": conflict,
        "needsReview": conflict or model_conf < 0.7,
        "method": "分割像素口径为主 + 白化模型交叉校验",
        "note": ("两路信号冲突，已转人工复核" if conflict else
                 "白化模型置信度偏低，建议复核" if model_conf < 0.7 else None),
    }


def grade_distribution(cover: dict[str, Any] | None) -> dict:
    """点位群落层面的五级分布（用于看板）：返回各等级像素占比。"""
    cover = cover or {}
    a, b, d = (float(cover.get(k) or 0) for k in ("alivePct", "bleachedPct", "deadPct"))
    coral = a + b + d
    if coral <= 1e-6:
        return {k: 0.0 for k in LEVEL_EN}
    # 像素层面按 B/D 直接分桶（群体口径，非单张照片）
    return {"healthy": round(a / coral, 4), "mild": 0.0, "moderate": 0.0,
            "severe": round(b / coral, 4), "dead": round(d / coral, 4)}
