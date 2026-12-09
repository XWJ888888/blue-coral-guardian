#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
agent.api —— ⑪ 接口适配层（FastAPI Router）
=============================================
所有新能力都挂在 `/agent/v2/*` 前缀下，**不改动原有任何接口**：

  感知接入    POST /ingest/image | /ingest/video | /ingest/sensor
  研判        POST /analyze | /analyze/json            ← APP 只改调用地址即可
  任务        GET  /tasks/{id} | POST /tasks/{id}/resume
  点位        GET  /points | POST /points | GET /points/{id}/context
  点位库      GET  /sites | GET /sites/{id}/forecast | GET /sites/rank
  记忆        GET  /memory/search
  知识        GET  /kb/search
  告警        GET  /alerts | POST /alerts/{id}/close
  复核        GET  /reviews | POST /reviews/{id}/resolve
  阈值        GET  /thresholds | POST /thresholds
  报告        GET  /report/{lang}/{fmt}?analysisId=...   ← 原生 <a download> 可下
  能力        GET  /capabilities

依赖注入：`build_router(deps)`，deps 需提供
    segment_cover(img) -> {cover, groups, pred, ...}
    bleach(img) -> {label, labelCn, confidence, consensus, ...}
    classify_genus(img, pred) -> {top:[{genus,confidence}], ...}（可选）
"""
from __future__ import annotations

import base64
import io
import json
import time
from pathlib import Path
from typing import Any

from fastapi import APIRouter, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from starlette.concurrency import run_in_threadpool
from PIL import Image

from . import config, memory, perception, planner
from .knowledge import kb as get_kb
from .runtime import AgentRuntime

try:
    import reef_regions as RR
except ImportError:
    RR = None


def build_router(deps: dict | None = None, runtime: "AgentRuntime | None" = None) -> APIRouter:
    router = APIRouter(prefix="/agent/v2", tags=["agent-v2"])
    runtime = runtime or AgentRuntime(deps=deps or {})
    memory.init()
    try:
        memory.ensure_site_points()
    except Exception:
        pass

    # ------------------------------------------------------------ 能力清单
    @router.get("/capabilities")
    def capabilities():
        """能力 + 实测指标，前端「能力标注」直接读这个，避免写死在页面里。"""
        metrics = {}
        mf = Path(config.AGENT_DIR / "metrics.json")
        if mf.exists():
            try:
                metrics = json.loads(mf.read_text(encoding="utf-8"))
            except Exception:
                metrics = {}
        cov = {}
        if RR is not None:
            try:
                idx = RR._load_index()
                sites = idx.get("sites", {})
                years = sorted({int(y) for s in sites.values() for y in (s.get("years") or {})})
                by_region: dict[str, int] = {}
                for sid in sites:
                    s = RR.SITE_BY_ID.get(sid) or {}
                    by_region[s.get("region", "未知")] = by_region.get(s.get("region", "未知"), 0) + 1
                cov = {"sitesTotal": len(RR.SITES), "sitesWithData": len(sites),
                       "years": years, "byRegion": by_region,
                       "source": idx.get("source"),
                       "updatedAt": idx.get("builtAt")}
            except Exception:
                cov = {}
        info = (deps.get("modelInfo") if isinstance(deps, dict) else {}) or {}
        # 只回传可序列化的模型元信息（deps 里还有函数对象，不能直接透传）
        models = {k: v for k, v in info.items()
                  if isinstance(v, (str, int, float, bool, list, dict, type(None)))}
        species = {}
        try:
            from .species_id import identifier
            si = identifier()
            species = {"catalogSpecies": len(si.species),
                       "probeTrained": bool(si.load_probe()),
                       "genera": len({x["genus"] for x in si.species})}
        except Exception:
            species = {}
        return {
            "agent": {"version": "1.0.0", "pattern": "plan → tool dispatch → reflect",
                      "tools": runtime.registry.describe()},
            "models": models,
            "speciesCatalog": species,
            "coverage": cov,
            "metrics": metrics,
            "thresholds": memory.get_thresholds(),
            "memory": memory.stats(),
            "endpoints": sorted({r.path for r in router.routes}),
        }

    @router.get("/health")
    def health():
        return {"ok": True, "agent": "CoralReefGuardAgent/1.0.0",
                "tools": runtime.registry.names(), "memory": memory.stats()}

    # ------------------------------------------------------------ 感知接入
    @router.post("/ingest/image")
    async def ingest_image(file: UploadFile = File(...), lat: float = Form(None),
                          lon: float = Form(None), pointId: str = Form("unbound"),
                          source: str = Form("app_upload"), ts: str = Form(None)):
        data = await file.read()
        if not data:
            raise HTTPException(400, "空文件")
        try:
            obs = perception.ingest_image(data, {"lat": lat, "lon": lon, "pointId": pointId,
                                                 "source": source, "ts": ts})
        except Exception as e:
            raise HTTPException(400, f"无法解析图片：{e}")
        # 落盘留证（复现与训练回流用）
        path = config.UPLOAD_DIR / f"{int(time.time())}_{file.filename or 'upload.jpg'}"
        try:
            path.write_bytes(data)
        except Exception:
            path = None
        rec = memory.add_observation({"point_id": pointId, "kind": "image",
                                      "ts": obs["ts"], "lat": lat, "lon": lon,
                                      "path": str(path) if path else None,
                                      "quality": obs["quality"], "meta": {"source": source}})
        return {"ok": True, "obsId": rec["id"], "quality": obs["quality"],
                "size": obs.get("size"), "issues": obs.get("issues")}

    @router.post("/ingest/video")
    async def ingest_video(file: UploadFile = File(...), lat: float = Form(None),
                           lon: float = Form(None), pointId: str = Form("unbound"),
                           maxFrames: int = Form(12)):
        data = await file.read()
        if not data:
            raise HTTPException(400, "空文件")
        obs = perception.ingest_video(data, {"lat": lat, "lon": lon, "pointId": pointId,
                                             "maxFrames": maxFrames})
        if obs.get("image") is None:
            raise HTTPException(422, "视频解码失败：" + "；".join(obs.get("issues") or []))
        rec = memory.add_observation({"point_id": pointId, "kind": "video_frame",
                                      "ts": obs["ts"], "lat": lat, "lon": lon,
                                      "quality": obs["quality"],
                                      "meta": {"frames": obs.get("frames"), "scores": obs.get("frameScores")}})
        return {"ok": True, "obsId": rec["id"], "frames": obs.get("frames"),
                "quality": obs["quality"], "frameScores": obs.get("frameScores")}

    @router.post("/ingest/sensor")
    def ingest_sensor(payload: dict):
        s = perception.ingest_sensor(payload)
        rec = memory.add_observation({"point_id": payload.get("pointId") or "unbound",
                                      "kind": "sensor", "ts": s["ts"],
                                      "lat": s.get("lat"), "lon": s.get("lon"),
                                      "quality": s.get("quality"),
                                      "meta": {"features": s.get("features"),
                                               "coverage": s.get("coverage"),
                                               "samples": len(s.get("series") or [])}})
        return {"ok": True, "obsId": rec["id"], "features": s.get("features"),
                "coverage": s.get("coverage"), "issues": s.get("issues")}

    # ------------------------------------------------------------ 研判
    @router.post("/analyze")
    async def analyze(file: UploadFile = File(None), lat: float = Form(None),
                      lon: float = Form(None), year: int = Form(None),
                      pointId: str = Form(None), question: str = Form(None),
                      sensor: str = Form(None), taskId: str = Form(None),
                      report: bool = Form(True)):
        req: dict[str, Any] = {"kind": "image", "lat": lat, "lon": lon, "year": year,
                               "pointId": pointId or "unbound", "question": question,
                               "report": report, "source": "app_upload"}
        if file is not None:
            data = await file.read()
            if data:
                req["imageBytes"] = data
        if sensor:
            try:
                req["sensor"] = json.loads(sensor)
                if req["kind"] == "image" and not file:
                    req["kind"] = "sensor"
            except Exception:
                raise HTTPException(400, "sensor 字段需为 JSON")
        elif file is None:
            req["kind"] = "sensor"
        out = runtime.run(req, task_id=taskId)
        return JSONResponse(_json_safe(out))

    @router.post("/analyze/app")
    async def analyze_for_app(file: UploadFile = File(None), lat: float = Form(None),
                              lon: float = Form(None), year: int = Form(None),
                              pointId: str = Form(None), question: str = Form(None),
                              enhance_first: bool = Form(False), count: bool = Form(True)):
        """APP 兼容入口：**响应体与原有 /analyze 同形**，APP 只改 URL 即可用上 Agent。

        原有字段（cover/bleaching/coralRegion/gbAssessment/climate/restoration…）全部保留，
        Agent 新增能力放在 `agent` 一个键里（species/thermal/priority/alerts/report/trace），
        前端不改也不会报错；想展示就用 `agent.*` 取。
        """
        req: dict[str, Any] = {"kind": "image", "lat": lat, "lon": lon, "year": year,
                               "pointId": pointId or "unbound", "question": question,
                               "report": True, "source": "app_upload"}
        if file is not None:
            data = await file.read()
            if data:
                req["imageBytes"] = data
        else:
            raise HTTPException(400, "缺少图片")
        out = runtime.run(req)
        body = dict(out.get("appPayload") or {})
        body["agent"] = {
            "taskId": out.get("taskId"), "analysisId": out.get("analysisId"),
            "summary": out.get("summary"), "trace": out.get("trace"),
            "reflection": out.get("reflection"), "review": out.get("review"),
            "species": (out.get("result") or {}).get("species"),
            "thermal": (out.get("result") or {}).get("thermal"),
            "priority": (out.get("result") or {}).get("priority"),
            "citations": (out.get("result") or {}).get("citations"),
            "report": (out.get("result") or {}).get("report"),
            "pointBinding": out.get("pointBinding"),
            "plan": out.get("plan"),
        }
        return JSONResponse(_json_safe(body))

    @router.post("/chat")
    async def chat(payload: dict):
        """APP 多模态对话：文字 + 可选图片(单/多张) + 会话上下文。
        意图识别 → 图片走 Agent 工具链 / 无图走知识库 → 自然语言整理。"""
        from . import chat as CH
        question = (payload.get("question") or payload.get("message") or "").strip()
        if not question and not payload.get("imageBase64"):
            raise HTTPException(400, "请提供问题或图片")
        sess = payload.get("sessionId") or CH.new_session()
        intent = CH.classify_intent(question)
        CH.remember(sess, "user", question or "[上传图片]")
        CH.LAST_SOURCES.clear()
        images = payload.get("images") or []
        single = payload.get("imageBase64")
        if single and not images:
            images = [single]
        results = []
        from .locks import INFER_LOCK

        def _run_one(raw: bytes) -> dict:
            req = {"kind": "image", "imageBytes": raw, "question": question,
                   "lat": payload.get("lat"), "lon": payload.get("lon"),
                   "year": payload.get("year"), "pointId": payload.get("pointId") or "unbound",
                   "report": intent["intent"] == "report", "source": "app_chat"}
            with INFER_LOCK:                       # 与 /analyze、预热共用一把 GPU 推理锁
                return runtime.run(req)

        for b64 in images[:4]:                    # 最多 4 张，避免移动端超时
            try:
                raw = base64.b64decode(str(b64).split(",")[-1])
            except Exception:
                continue
            # 同步推理放线程池执行，不阻塞 event loop（health/页面请求可并发响应）
            try:
                results.append(await run_in_threadpool(_run_one, raw))
            except Exception as e:
                results.append({"error": f"{type(e).__name__}: {e}"})
        if results:
            answer = CH.build_answer(intent["intent"], results[0], question)
            if len(results) > 1:
                answer += f"（本次共分析 {len(results)} 张图片，以上为首张综合结论）"
        else:
            kb = get_kb()
            hits = []
            try:
                hits = kb.search(question) if hasattr(kb, "search") else []
            except Exception:
                pass
            answer = CH.no_image_answer(intent["intent"], question, hits,
                                        context=payload.get("context"))
        # 可选 LLM 增强：DeepSeek/OpenAI 兼容端点润色本地答案；
        # 未配置或不可用时原样返回，问答始终可用。
        try:
            from . import llm_bridge as _LLM
            if _LLM.available():
                answer = await run_in_threadpool(
                    _LLM.enhance, question, answer,
                    str(payload.get("context") or ""))
        except Exception:
            pass
        CH.remember(sess, "assistant", answer)
        return _json_safe({"sessionId": sess, "answer": answer,
                           "intent": intent, "imagesAnalyzed": len(results),
                           "sources": [dict(s) for s in CH.LAST_SOURCES],
                           "contextTurns": len(CH.context(sess)) // 2,
                           "results": [{"taskId": r.get("taskId"),
                                        "summary": r.get("summary")} for r in results]})

    @router.post("/analyze/json")
    def analyze_json(payload: dict):
        req: dict[str, Any] = {k: payload.get(k) for k in
                               ("lat", "lon", "year", "pointId", "question", "sensor", "kind")}
        req["pointId"] = req.get("pointId") or "unbound"
        req["question"] = req.get("question") or ""
        if payload.get("imageBase64"):
            try:
                req["imageBytes"] = base64.b64decode(payload["imageBase64"].split(",")[-1])
            except Exception:
                raise HTTPException(400, "imageBase64 解码失败")
        elif payload.get("imagePath"):
            req["image"] = payload["imagePath"]
        if payload.get("sensor"):
            req["sensor"] = payload["sensor"]
        out = runtime.run(req, task_id=payload.get("taskId"))
        return JSONResponse(_json_safe(out))

    @router.get("/tasks/{task_id}")
    def task(task_id: str):
        t = memory.get_task(task_id)
        if not t:
            raise HTTPException(404, "任务不存在")
        return _json_safe(t)

    @router.post("/tasks/{task_id}/resume")
    def resume(task_id: str):
        return _json_safe(runtime.resume(task_id))

    # ------------------------------------------------------------ 点位
    @router.get("/points")
    def points(limit: int = 200):
        return {"items": memory.list_points(limit)}

    @router.post("/points")
    def add_point(payload: dict):
        lat, lon = payload.get("lat"), payload.get("lon")
        site = None
        if RR is not None and lat is not None and lon is not None:
            m = RR.match_point(lat, lon)
            site = (m.get("site") or {}).get("id")
        p = memory.upsert_point({"name": payload.get("name") or "未命名点位",
                                 "lat": lat, "lon": lon, "site_id": site,
                                 "region": (payload.get("region") or
                                            ((RR.match_point(lat, lon).get("site") or {}).get("region")
                                             if (RR and lat is not None) else None)),
                                 "reef_type": payload.get("reefType"),
                                 "contact": payload.get("contact"), "note": payload.get("note")})
        return {"ok": True, "point": p}

    @router.get("/points/{point_id}/context")
    def point_context(point_id: str, q: str = ""):
        ctx = memory.point_context(point_id)
        sims = memory.recall(q or "白化 覆盖 优先级", point_id=point_id, k=5) if q else []
        return {"pointId": point_id, "context": ctx, "similar": sims,
                "thermal": memory.thermal(point_id)}

    @router.get("/sites")
    def sites(region: str = "", q: str = ""):
        if RR is None:
            raise HTTPException(503, "点位库不可用")
        idx = RR._load_index().get("sites", {})
        items = []
        for s in RR.SITES:
            if region and s["region"] != region:
                continue
            if q and q not in (s["nameCn"] + s["nameEn"]):
                continue
            d = idx.get(s["id"]) or {}
            f = RR.forecast(s["id"]) if d else {}
            items.append({**s, "hasData": bool(d),
                          "years": sorted(int(y) for y in (d.get("years") or {})),
                          "dhwMax": (f or {}).get("dhwMax"), "level": (f or {}).get("level"),
                          "dataSource": d.get("source")})
        return {"total": len(items), "items": items}

    @router.get("/sites/rank")
    def sites_rank(region: str = "", year: int = Query(None), top: int = 20):
        if RR is None:
            raise HTTPException(503, "点位库不可用")
        return {"items": RR.rank_sites(region or None, year, top)}

    @router.get("/sites/{site_id}/forecast")
    def site_forecast(site_id: str, year: int = Query(None)):
        if RR is None:
            raise HTTPException(503, "点位库不可用")
        f = RR.forecast(site_id, year)
        if not f.get("available"):
            return JSONResponse({"ok": False, **f}, status_code=200)
        return {"ok": True, "forecast": f}

    # ------------------------------------------------------------ 记忆 / 知识
    @router.get("/memory/search")
    def memory_search(q: str, pointId: str = "", k: int = 5):
        return {"query": q, "hits": memory.recall(q, point_id=pointId or None, k=k)}

    @router.get("/kb/search")
    def kb_search(q: str, k: int = 4):
        kbase = get_kb()
        return {"query": q, "hits": kbase.search(q, k=k), "docs": len(kbase.items)}

    # ------------------------------------------------------------ 告警 / 复核 / 阈值
    @router.get("/alerts")
    def alerts(status: str = "", limit: int = 100):
        return {"items": memory.list_alerts(status, limit),
                "open": len(memory.list_alerts("open", 500))}

    @router.post("/alerts/{alert_id}/close")
    def close_alert(alert_id: str, payload: dict | None = None):
        p = payload or {}
        a = memory.close_alert(alert_id, p.get("note") or "", p.get("by") or "")
        if not a:
            raise HTTPException(404, "告警不存在")
        return {"ok": True, "alert": a}

    @router.get("/reviews")
    def reviews(status: str = "open", limit: int = 100):
        return {"items": memory.list_reviews(status, limit),
                "open": len(memory.list_reviews("open", 500))}

    @router.post("/reviews/{review_id}/resolve")
    def resolve(review_id: str, payload: dict):
        r = memory.resolve_review(review_id, payload, payload.get("assignee") or "")
        if not r:
            raise HTTPException(404, "工单不存在")
        return {"ok": True, "review": {"id": r["id"], "status": r["status"],
                                       "resolvedAt": r["resolved_at"]},
                "note": "人工核验结果已回写记忆池，并作为样本进入后续迭代"}

    @router.get("/thresholds")
    def thresholds():
        return {"thresholds": memory.get_thresholds(), "rules": config.ALERT_RULES}

    @router.post("/thresholds")
    def set_thresholds(payload: dict):
        out = {}
        for k, v in (payload or {}).items():
            if k in config.ALERT_RULES:
                try:
                    out = memory.set_threshold(k, float(v))
                except Exception:
                    continue
        return {"ok": True, "thresholds": out or memory.get_thresholds()}

    # ------------------------------------------------------------ 报告下载（原生）
    @router.get("/report/{lang}/{fmt}")
    def download_report(lang: str = "zh", fmt: str = "pdf",
                        analysisId: str = Query(None), pointId: str = Query(None)):
        a = memory.get_analysis(analysisId) if analysisId else memory.latest_analysis(pointId)
        if not a:
            raise HTTPException(404, "没有可导出的研判记录：请先完成一次分析")
        res = a.get("result") or {}
        rep = (res.get("report") or {}).get("files") or {}
        key = f"{'zh' if lang.startswith('zh') else 'en'}_{'pdf' if fmt == 'pdf' else 'html'}"
        f = rep.get(key)
        if not f:
            raise HTTPException(404, f"该记录没有 {key} 文件，请重新生成报告")
        path = config.REPORT_DIR / f["file"]
        if not path.exists():
            raise HTTPException(404, "报告文件已丢失，请重新生成")
        media = "application/pdf" if fmt == "pdf" else "text/html; charset=utf-8"
        return FileResponse(str(path), media_type=media, filename=f["file"])

    return router


def _json_safe(obj):
    """递归清洗 NaN/Inf，避免 JSON 序列化 500（沿用 serve_fusion 的做法）。"""
    import math
    if isinstance(obj, dict):
        return {k: _json_safe(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_json_safe(v) for v in obj]
    if isinstance(obj, float):
        if math.isnan(obj) or math.isinf(obj):
            return None
        return obj
    if hasattr(obj, "item"):
        try:
            return _json_safe(obj.item())
        except Exception:
            return str(obj)
    return obj
