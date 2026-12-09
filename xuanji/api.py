#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""玄玑 · FastAPI 路由（可挂载到任意 FastAPI app，不侵入原接口）。

端点：
  POST /xuanji/ask        问答（带溯源）
  POST /xuanji/chat       兼容 APP：question/context/images（图片仍走原识别链）
  GET  /xuanji/status     版本、来源、知识条数、后端状态
  POST /xuanji/rebuild    重建知识底座（迭代后立即生效）
  GET  /xuanji/eval       跑领域评测
  POST /xuanji/feedback   问答打分回流
"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException

from . import config as C, builder, engine, evaluate, retrieve, evidence, workbench

router = APIRouter(prefix="/xuanji", tags=["xuanji"])


@router.post("/ask")
async def ask(payload: dict):
    q = (payload.get("question") or payload.get("message") or "").strip()
    if not q:
        raise HTTPException(400, "问题为空")
    return engine.ask(q, context=payload.get("context"), history=payload.get("history"),
                      top_k=int(payload.get("topK") or C.TOP_K))


@router.post("/chat")
async def chat(payload: dict):
    """APP 入口：纯文本走玄玑；若带图片，仍返回提示让用户走 /analyze（保持原链路）。"""
    q = (payload.get("question") or payload.get("message") or "").strip()
    images = payload.get("images") or ([payload["imageBase64"]] if payload.get("imageBase64") else None)
    r = engine.ask(q or "请描述这张图片", context=payload.get("context") or payload.get("analysis"),
                   history=payload.get("history"))
    if images:
        r["note"] = "图片识别请使用 /analyze 或 /agent/v2/analyze/app；本接口负责文本研判与问答。"
    return r


@router.post("/evidence")
async def build_evidence(payload: dict):
    """把一次识别结果（/analyze body）规范化为多模态证据包。"""
    body = payload.get("analysis") or payload
    return {"ok": True, "evidence": evidence.from_analysis(
        body, meta={k: payload.get(k) for k in ("lat", "lon", "siteName", "year")})}


@router.post("/multimodal")
async def multimodal(payload: dict):
    """多模态联合研判：analysis（识别 body）+ flow + 问题 → 带图像证据的专家研判。"""
    flow = payload.get("flow") or "perceive"
    body = payload.get("analysis") or payload.get("imageAnalysis")
    # 支持直接传已规范化证据包
    eb = payload.get("evidence")
    return workbench.run(flow, payload.get("inputs") or {},
                         polish=bool(payload.get("polish", True)),
                         analysis=body if not eb else None,
                         evidence_bundle=eb)


@router.post("/chart-image")
async def chart_image(payload: dict):
    """科研级分析图：把一次研判结果渲染为出版风 PNG（base64 data URI）。"""
    from . import sci_charts
    img = sci_charts.render(payload)
    return {"ok": bool(img), "image": img}


@router.post("/reload-archive")
async def reload_archive():
    """NOAA 42 年档案增量落盘后即时生效（抓取脚本每 5 年自动调用）。"""
    import sys as _sys
    from pathlib import Path as _P
    root = C.CODE_ROOT
    for sp in (str(root / "scripts"), str(root.parent / "scripts")):
        if sp not in _sys.path:
            _sys.path.insert(0, sp)
    try:
        import noaa_live as _NL
        if not hasattr(_NL, "reload_archive"):
            return {"ok": False, "error": "服务端 noaa_live.py 版本过旧，需重启"}
        return {"ok": True, "result": _NL.reload_archive()}
    except Exception as e:
        return {"ok": False, "error": str(e)[:160]}


@router.get("/status")
async def status():
    manifest = {}
    if C.MANIFEST_PATH.exists():
        import json
        manifest = json.loads(C.MANIFEST_PATH.read_text(encoding="utf-8"))
    return {"ok": True, "model": C.MODEL_NAME, "version": C.VERSION,
            "backend": engine._pick_backend(), "llmKeyConfigured": bool(C.LLM_KEY),
            "knowledge": {"docs": manifest.get("docCount", 0), "builtAt": manifest.get("builtAt"),
                          "counts": manifest.get("counts", {})},
            "sources": {k: v.get("exists") for k, v in manifest.get("sources", {}).items()}}


@router.post("/rebuild")
async def rebuild():
    retrieve.invalidate()
    m = builder.build()
    return {"ok": True, "version": m["version"], "docCount": m["docCount"], "counts": m["counts"]}


@router.get("/eval")
async def eval_():
    return evaluate.run(verbose=False)


@router.post("/feedback")
async def feedback(payload: dict):
    q = payload.get("question") or ""
    a = payload.get("answer") or ""
    if not q or not a:
        raise HTTPException(400, "question 与 answer 必填")
    return engine.record_feedback(q, a, int(payload.get("rating") or 0), payload.get("note") or "")
