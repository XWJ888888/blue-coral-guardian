#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""玄玑 · 推理引擎：检索证据 → 可插拔后端生成 → 强制溯源 → 反馈回流。

后端：
  api     DeepSeek / OpenAI 兼容接口（需 CORAL_LLM_KEY）
  offline 零依赖抽取式回答（无网络、无 key 也永不空白）
  auto    有 key 走 api，失败自动降级 offline
"""
from __future__ import annotations

import json
import re
import time
import urllib.request
from datetime import datetime

from . import config as C
from . import retrieve

_SYSTEM = ""


def system_prompt() -> str:
    global _SYSTEM
    if not _SYSTEM:
        p = C.PROMPT_DIR / "system.md"
        _SYSTEM = p.read_text(encoding="utf-8") if p.exists() else "你是珊瑚礁保育助手，只依据证据回答。"
    return _SYSTEM


def _pack_evidence(hits: list[dict]) -> str:
    lines, total = [], 0
    for i, h in enumerate(hits, 1):
        seg = (f"[{i}] ID={h['id']}｜来源={h['source']}\n"
               f"标题：{h['title']}\n内容：{h['text'][:700]}")
        if total + len(seg) > C.MAX_CONTEXT_CHARS:
            break
        lines.append(seg)
        total += len(seg)
    return "\n\n".join(lines)


def _api_answer(question: str, hits: list[dict], history: list[dict] | None) -> str:
    evidence = _pack_evidence(hits)
    msgs = [{"role": "system", "content": system_prompt()}]
    for h in (history or [])[-6:]:
        msgs.append({"role": "user" if h.get("role") == "user" else "assistant",
                     "content": str(h.get("content", ""))[:500]})
    msgs.append({"role": "user", "content":
                 f"问题：{question}\n\n【证据】\n{evidence}\n\n"
                 "请严格按身份与引用格式作答；若证据中缺少回答所需事实，明确说明不足。"})
    body = json.dumps({"model": C.LLM_MODEL, "messages": msgs,
                       "temperature": 0.25, "max_tokens": 900}).encode("utf-8")
    req = urllib.request.Request(
        C.LLM_BASE.rstrip("/") + "/chat/completions", data=body,
        headers={"Authorization": "Bearer " + C.LLM_KEY, "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=C.LLM_TIMEOUT) as r:
        obj = json.loads(r.read().decode("utf-8"))
    return (obj.get("choices") or [{}])[0].get("message", {}).get("content", "").strip()


def _offline_answer(question: str, hits: list[dict]) -> str:
    """抽取式兜底：把证据直接组织成可引用回答，绝不生成证据外内容。"""
    if not hits:
        return ("现有资料不足以可靠回答这个问题。建议补充具体坐标/年份或上传水下照片，"
                "或参考 GB/T 45025-2024《珊瑚礁生态修复监测和效果评估技术指南》。")
    best = hits[0]
    lines = [f"依据现有资料，关于「{question}」：", ""]
    for i, h in enumerate(hits[:3], 1):
        txt = h["text"]
        # 取与问题最相关的前两句，避免长段堆砌
        sents = re.split(r"(?<=[。；！])", txt)
        keep = [s for s in sents if s.strip()][:3]
        lines.append(f"{i}. {h['title']}：{' '.join(keep)[:420]}【来源：{h['source']}｜{h['id']}】")
    lines.append("")
    lines.append("依据：" + "、".join(h["id"] for h in hits[:3]))
    lines.append("注：以上为知识库原文摘录，未做推断；AI 判读不替代人工潜水核查。")
    return "\n".join(lines)


def _pick_backend() -> str:
    b = C.BACKEND
    if b not in ("auto", "api", "offline"):
        b = "auto"
    if b == "offline":
        return "offline"
    if b == "api" or (b == "auto" and C.LLM_KEY):
        return "api"
    return "offline"


def ask(question: str, context: dict | None = None, history: list[dict] | None = None,
        top_k: int | None = None) -> dict:
    t0 = time.time()
    q = (question or "").strip()
    if not q:
        return {"ok": False, "error": "问题为空", "model": C.MODEL_NAME, "version": C.VERSION}
    hits = retrieve.search(q, k=top_k or C.TOP_K)
    backend = _pick_backend()
    used = backend
    try:
        if backend == "api":
            answer = _api_answer(q, hits, history)
            if not answer:
                raise ValueError("empty api answer")
        else:
            answer = _offline_answer(q, hits)
    except Exception as e:
        if C.BACKEND == "api":
            return {"ok": False, "error": f"生成后端不可用：{type(e).__name__}: {e}",
                    "model": C.MODEL_NAME, "version": C.VERSION}
        used = "offline"
        answer = _offline_answer(q, hits)
    # 合规护栏：API 回答若完全不引用，补一段依据清单，避免"无来源结论"
    if used == "api" and "【来源：" not in answer and hits:
        answer += "\n\n依据：" + "、".join(f"{h['id']}（{h['source']}）" for h in hits[:3])
    return {
        "ok": True, "answer": answer, "model": C.MODEL_NAME, "version": C.VERSION,
        "backend": used, "sources": [{"id": h["id"], "title": h["title"], "source": h["source"],
                                      "score": h["score"], "kind": h.get("kind", "")} for h in hits],
        "evidenceCount": len(hits), "latencyMs": int((time.time() - t0) * 1000),
        "context": context or {},
    }


def record_feedback(question: str, answer: str, rating: int, note: str = "") -> dict:
    """问答反馈回流：accepted(>=4) 的问答对可进入下一轮评测/SFT 集。"""
    C.ensure_dirs()
    row = {"at": datetime.now().astimezone().isoformat(timespec="seconds"),
           "question": question[:800], "answer": answer[:2000],
           "rating": int(rating), "note": note[:400], "version": C.VERSION}
    with open(C.FEEDBACK_PATH, "a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")
    return {"ok": True, "recorded": True, "accepted": int(rating) >= 4}


if __name__ == "__main__":
    import sys
    q = " ".join(sys.argv[1:]) or "西沙 1998 年热压力如何？"
    r = ask(q)
    print(json.dumps(r, ensure_ascii=False, indent=2)[:4000])
