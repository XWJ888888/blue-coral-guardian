#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""玄玑 · 全部配置集中在此，迭代只改这里 + prompts/ + evalset.json。"""
from __future__ import annotations

import os
from pathlib import Path

VERSION = "0.6.0"
MODEL_NAME = "玄玑·珊瑚礁保育大模型"
MODEL_NAME_EN = "XuanJi Reef Conservation Model"

CODE_ROOT = Path(__file__).resolve().parent.parent          # CODE/
DATA = CODE_ROOT / "data"
XJ_DIR = DATA / "xuanji"
KB_PATH = XJ_DIR / "kb.json"                                # 统一知识底座（构建产物）
MANIFEST_PATH = XJ_DIR / "manifest.json"                    # 版本/来源/校验和
EVAL_PATH = XJ_DIR / "evalset.json"                         # 评测集（可增补）
FEEDBACK_PATH = XJ_DIR / "feedback.jsonl"                   # 问答反馈回流
PROMPT_DIR = Path(__file__).resolve().parent / "prompts"

# ---- 生成后端：api=DeepSeek 等 OpenAI 兼容接口；offline=零依赖抽取兜底 ----
BACKEND = os.environ.get("XUANJI_BACKEND", "auto").lower()   # auto|api|offline
LLM_KEY = os.environ.get("CORAL_LLM_KEY", "")
LLM_BASE = os.environ.get("CORAL_LLM_BASE", "https://api.deepseek.com/v1")
LLM_MODEL = os.environ.get("CORAL_LLM_MODEL", "deepseek-chat")
LLM_TIMEOUT = float(os.environ.get("XUANJI_LLM_TIMEOUT", "20"))

# ---- 检索参数（调优只需改环境变量或这里）----
TOP_K = int(os.environ.get("XUANJI_TOP_K", "5"))
MIN_SCORE = float(os.environ.get("XUANJI_MIN_SCORE", "0.08"))
MAX_CONTEXT_CHARS = int(os.environ.get("XUANJI_CTX_CHARS", "2600"))  # 送进 LLM 的证据上限
ANSWER_MAX_CHARS = int(os.environ.get("XUANJI_ANSWER_CHARS", "1400"))

# ---- 数据来源（构建索引时发现哪些用哪些，缺失自动跳过，绝不编造）----
# 本地：CODE/data/…；服务器：/www/blue-san/data/…（两者都要能找到，rebuild 才有意义）
SERVER_ROOT = CODE_ROOT.parent


def _first(*paths):
    for p in paths:
        if p.exists():
            return p
    return paths[0]  # 返回一个不存在的路径供 manifest 标注 exists=false


SOURCES = {
    "corals_db": _first(DATA / "corals" / "corals.db", SERVER_ROOT / "data/corals/corals.db"),
    "fauna_db": _first(DATA / "fauna" / "fauna.db", SERVER_ROOT / "data/fauna/fauna.db"),
    "agent_kb": _first(DATA / "agent" / "kb.json", SERVER_ROOT / "data/agent/kb.json"),
    "species_prior": _first(DATA / "agent/species_prior.json", SERVER_ROOT / "data/agent/species_prior.json"),
    "metrics": _first(DATA / "agent/metrics.json", SERVER_ROOT / "data/agent/metrics.json"),
    "noaa_archive": _first(DATA / "noaa/climate_index.json", SERVER_ROOT / "data/noaa/climate_index.json"),
    "monitor_db": _first(DATA / "monitor/monitor.db", SERVER_ROOT / "data/monitor/monitor.db"),
    "tech_report": _first(SERVER_ROOT / "docs/蓝珊智护_技术报告_20261202.md",
                          CODE_ROOT.parent / "docs/蓝珊智护_技术报告_20261202.md"),
    "closure_doc": _first(SERVER_ROOT / "docs/监测数据库与模型进化闭环.md",
                          CODE_ROOT.parent / "docs/监测数据库与模型进化闭环.md"),
}


# ---- 过期表述清洗：历史报告里的"待办/构建中"若被当现状引用会误导，构建索引时剔除 ----
STALE_PHRASES = [
    "待档案构建完成后二次部署", "后台构建中", "待补全", "TODO", "待开发", "下一轮再做",
]

def ensure_dirs():
    XJ_DIR.mkdir(parents=True, exist_ok=True)
    PROMPT_DIR.mkdir(parents=True, exist_ok=True)
