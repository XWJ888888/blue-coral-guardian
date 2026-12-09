#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""可选 LLM 增强层（DeepSeek / 任意 OpenAI 兼容端点）
================================================================
设计原则：
  1. 纯增强、可降级——LLM 不可用（无 key/断网/超时）时原样返回本地答案，
     绝不让 APP 问答因为外部 API 挂掉而不可用。
  2. key 只从环境变量读取，绝不写入代码/文件/日志：
       CORAL_LLM_BASE   OpenAI 兼容端点，如 https://api.deepseek.com/v1
       CORAL_LLM_KEY    API key
       CORAL_LLM_MODEL  模型名，默认 deepseek-chat
       CORAL_LLM_ENABLE  设为 0 可关闭增强
  3. 本地答案作为"事实依据"注入 prompt，让 LLM 只做组织语言，
     不允许它编造本地答案里没有的数字/物种/结论。
"""
from __future__ import annotations

import os
import time

_LOCAL = os.environ.get("CORAL_LLM_BASE", "").strip().rstrip("/")
_KEY = os.environ.get("CORAL_LLM_KEY", "").strip()
_MODEL = os.environ.get("CORAL_LLM_MODEL", "deepseek-chat").strip()
_ENABLED = os.environ.get("CORAL_LLM_ENABLE", "1").strip() != "0"
_TIMEOUT = 12

_SYSTEM = (
    "你是海洋珊瑚礁保育助手「珊海智护」的表达层。你会收到系统检索到的"
    "本地事实依据（知识库条目 / AI 识别实测结果），请据此用自然、专业、"
    "亲切的中文重新组织回答。硬性规则：\n"
    "1. 只能使用事实依据里出现的数字、物种名、坐标系与结论，不得编造或补充"
    "任何依据里没有的数据；依据不足就说依据不足。\n"
    "2. 保留依据中的来源提示与不确定性说明（如置信度偏低、需人工复核）。\n"
    "3. 回答简洁，一般 150 字以内，可用少量分点，不要寒暄套话。\n"
    "4. 直接回答问题本身，不要复述『根据依据』之类的元话语。"
)


def available() -> bool:
    """是否已正确配置可用的 LLM 端点。"""
    return bool(_ENABLED and _LOCAL and _KEY)


def enhance(question: str, local_answer: str, context: str = "") -> str:
    """用 LLM 润色本地答案；任何异常都回退到原答案。"""
    if not available() or not local_answer:
        return local_answer
    try:
        import json
        import urllib.request

        user_parts = [f"用户问题：{question or ''}".strip()]
        if context:
            user_parts.append(f"附加上下文：{context[:800]}")
        user_parts.append(f"本地事实依据（必须只据此作答）：\n{local_answer[:2500]}")
        body = json.dumps({
            "model": _MODEL,
            "messages": [
                {"role": "system", "content": _SYSTEM},
                {"role": "user", "content": "\n\n".join(user_parts)},
            ],
            "temperature": 0.3,
            "max_tokens": 700,
        }).encode("utf-8")
        req = urllib.request.Request(
            f"{_LOCAL}/chat/completions", data=body,
            headers={"Content-Type": "application/json",
                     "Authorization": f"Bearer {_KEY}"},
            method="POST")
        with urllib.request.urlopen(req, timeout=_TIMEOUT) as resp:
            obj = json.loads(resp.read().decode("utf-8"))
        text = (obj.get("choices") or [{}])[0].get("message", {}).get("content", "")
        text = str(text).strip()
        if not text:
            return local_answer
        # 安全兜底：LLM 若返回明显拒答/空话，用原答案
        if len(text) < 8 or text.startswith(("抱歉", "我无法", "作为AI")):
            return local_answer
        return text
    except Exception:
        # 断网 / key 失效 / 超时 —— 静默回退，不暴露内部错误给用户
        return local_answer
