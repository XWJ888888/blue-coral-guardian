#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""agent.config —— 阈值、路径、评分权重（全部可用环境变量覆盖，便于现场调参）。"""
from __future__ import annotations

import os
from pathlib import Path

CODE_ROOT = Path(__file__).resolve().parent.parent.parent      # CODE/
SCRIPTS = CODE_ROOT / "scripts"
DATA = CODE_ROOT / "data"
AGENT_DIR = DATA / "agent"
REPORT_DIR = CODE_ROOT / "web" / "reports"
UPLOAD_DIR = CODE_ROOT / "web" / "uploads"

AGENT_DIR.mkdir(parents=True, exist_ok=True)
REPORT_DIR.mkdir(parents=True, exist_ok=True)
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)

DB_PATH = Path(os.environ.get("CORAL_AGENT_DB", AGENT_DIR / "agent_memory.db"))
KB_PATH = AGENT_DIR / "kb.json"


def _f(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except Exception:
        return default


# ---------------- 识别与研判门槛 ----------------
BLEACH_ACCEPT = _f("CORAL_BLEACH_ACCEPT", 0.75)      # 白化结论可直接采信
BLEACH_REVIEW = _f("CORAL_BLEACH_REVIEW", 0.55)      # 低于此 → 复核工单
SPECIES_ACCEPT = _f("CORAL_SPECIES_ACCEPT", 0.35)    # 种级 top1 可直接展示
SPECIES_REVIEW = _f("CORAL_SPECIES_REVIEW", 0.15)    # 低于此 → 只给属级 + 复核
MIN_CORAL_COVER = _f("CORAL_MIN_COVER", 0.005)       # 珊瑚像素占比低于此判为"无珊瑚主体"

# ---------------- 告警阈值（可在后台面板改） ----------------
ALERT_RULES = {
    "dhw_warn": _f("CORAL_ALERT_DHW_WARN", 4.0),     # DHW≥4 → 白化预警
    "dhw_severe": _f("CORAL_ALERT_DHW_SEVERE", 8.0),  # DHW≥8 → 严重白化/死亡风险
    "bleach_ratio": _f("CORAL_ALERT_BLEACH_RATIO", 0.25),   # 珊瑚中白化占比≥25%
    "dead_ratio": _f("CORAL_ALERT_DEAD_RATIO", 0.15),
    "bleach_conf": _f("CORAL_ALERT_BLEACH_CONF", 0.80),
    "vulnerability": _f("CORAL_ALERT_VULN", 70.0),   # 脆弱性评分≥70
}

# ---------------- 优先级多因子权重（⑦） ----------------
PRIORITY_WEIGHTS = {
    "bleaching": _f("CORAL_W_BLEACH", 0.30),         # 白化等级/占比
    "vulnerability": _f("CORAL_W_VULN", 0.30),       # 气候脆弱性
    "germplasm": _f("CORAL_W_GERM", 0.20),           # 种质抗逆性（属/种耐热性）
    "accessibility": _f("CORAL_W_ACCESS", 0.20),     # 管护可达性（点位/交通/保护区）
}

# ---------------- 工具执行控制（③ 超时重试与异常分流） ----------------
TOOL_TIMEOUT = _f("CORAL_TOOL_TIMEOUT", 120.0)
TOOL_RETRIES = int(_f("CORAL_TOOL_RETRIES", 1))

# 区域预测可用年限（往前取多少年做"往年情况"）
HISTORY_YEARS = int(_f("CORAL_HISTORY_YEARS", 10))

DISCLAIMER = ("AI 识别结果用于辅助判读，不替代人工潜水核查；"
              "国标 GB/T 45025-2024 规定的站位布设、多时相复测、病害与补充量调查仍须人工执行。")
