#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
agent.runtime —— Agent 运行时（感知 → 规划 → 调度 → 研判 → 反思 → 闭环）
==========================================================================
一次 `run()` 的生命周期：

  1. 感知：图片/视频/传感器 → 标准化多模态数据（perception）
  2. 规划：拆子任务、标依赖、裁剪无数据链路（planner）
  3. 调度：逐个子任务调工具，超时重试、失败分流，检查点落库（tools + memory）
  4. 研判：汇总为「识别 + 气候韧性 + 国标 + 优先级 + 告警 + 报告」
  5. 反思：完整性/置信度/逻辑/基线四项审计，异常入样本库（reflection）
  6. 闭环：低置信开复核工单、越界发告警、生成中英报告、写记忆池

对 APP 的契约：返回值里的 `appPayload` 与原有 `/analyze` 字段同名同义，
前端即使不改也能显示覆盖率、白化、属级、国标；新增能力全部放在
`agent` / `species` / `thermal` / `priority` 等新字段里。
"""
from __future__ import annotations

import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from PIL import Image

from . import config, memory, perception, planner, reflection
from .tools import ToolRegistry, ToolSpec, build_tools

THOUGHTS = {
    "quality_gate": "先判断这张图能不能用——模糊/过暗/过曝的图给不出可信覆盖率，必须先拦。",
    "segment_cover": "用既有 SegFormer 权重做逐像素分割，得到活珊瑚/白化/死亡/藻类覆盖。",
    "bleach_classify": "白化是核心指标：调用已微调的 NOAA 二分类主判据，并与 Beit 交叉验证。",
    "species_identify": "先由属级模型圈定候选属，再用 BioCLIP 种级提示 + 区域先验把结论落到种。",
    "point_bind": "把 GPS 绑到最近的监测点位，确认是否在可预测范围内（60/150 km 闸门）。",
    "memory_recall": "同点位之前研判过什么？取回历史结论做对比，避免重复计算、也便于发现突变。",
    "thermal_stress": "取该点位往年热压力序列（DHW/白化年频次）+ 现场传感器，算气候韧性。",
    "kb_retrieve": "把判定依据对齐到国标与行业规范条款，结论要能溯源。",
    "gb_grade": "按 GB/T 45025-2024 整理指标并做三级评估（指标→站位→修复区）。",
    "priority_rank": "融合白化压力、气候脆弱性、种质抗逆性、管护可达性，给出投放优先级。",
    "alert_dispatch": "指标越界就发告警，字段沿用 APP 原有告警模板，保证前端不改也能显示。",
    "review_ticket": "证据不足的结论不硬给——生成复核工单，交给保育人员在原页面核验。",
    "report_generate": "把识别、环境、风险、优先级、国标依据汇总成中英管护报告。",
}


def _observe(tool: str, r: dict) -> str:
    if not isinstance(r, dict):
        return str(r)[:120]
    if tool == "quality_gate":
        return f"质量 {r.get('level')}（可用={r.get('usable')}），对比度 {r.get('contrast')}、清晰度 {r.get('sharpness')}"
    if tool == "segment_cover":
        c = r.get("cover") or {}
        return (f"活珊瑚 {c.get('alivePct')}、白化 {c.get('bleachedPct')}、死亡 {c.get('deadPct')}、"
                f"藻类 {c.get('algaePct')}（0-1 比例）；珊瑚像素占比 {c.get('coralTotalPct')}")
    if tool == "bleach_classify":
        cons = r.get("consensus") or {}
        return (f"判读={r.get('labelCn') or r.get('label')}，置信 {r.get('confidence')}；"
                f"交叉验证={'一致' if cons.get('agree') else (cons.get('altLabelCn') or '无')}")
    if tool == "species_identify":
        t1 = r.get("top1") or {}
        if not r.get("available"):
            return f"不可用：{r.get('reason')}"
        return (f"种级 top1={t1.get('scientificName')}（{t1.get('nameCn')}，{t1.get('confidence')}），"
                f"等级={r.get('level')}")
    if tool == "point_bind":
        s = (r.get("site") or {})
        return f"{r.get('level')}｜{s.get('nameCn')}｜{r.get('distanceKm')} km"
    if tool == "thermal_stress":
        f = r.get("forecast") or {}
        if not r.get("available"):
            return r.get("reason") or "无点位热压力数据"
        return (f"{f.get('year')} 年 DHWmax={f.get('dhwMax')}、≥4 天数={f.get('daysDhw4')}、"
                f"等级={f.get('level')}；韧性胁迫={(r.get('resilience') or {}).get('stressLevel')}")
    if tool == "kb_retrieve":
        hits = r.get("hits") or []
        return "命中 " + "、".join(f"{h['doc']}·{h['title']}" for h in hits[:2])
    if tool == "gb_grade":
        tla = ((r.get("threeLevelAssessment") or {}).get("levels") or {}).get("indicator") or {}
        return f"国标指标 {tla.get('assessableCount')}/{tla.get('totalCount')} 可评估，总体={r.get('overall') or tla.get('grade') or '—'}"
    if tool == "priority_rank":
        return f"优先级 {r.get('label')}（{r.get('score')} 分），主导因子={r.get('dominantFactor')}"
    if tool == "alert_dispatch":
        return f"触发告警 {r.get('triggered')} 条"
    if tool == "review_ticket":
        return "需要复核：" + "；".join(r.get("reasons") or []) if r.get("needed") else "无需复核"
    if tool == "report_generate":
        return f"生成 {len(r.get('files') or {})} 个文件（{','.join(r.get('langs') or [])}）"
    if tool == "memory_recall":
        pc = r.get("pointContext") or {}
        return f"历史研判 {pc.get('count')} 次，均分 {pc.get('baselineScore')}"
    return "完成"


class AgentRuntime:
    def __init__(self, deps: dict | None = None, registry: ToolRegistry | None = None):
        self.deps = deps or {}
        self.registry = registry or ToolRegistry(build_tools())

    # ------------------------------------------------------------ 入口
    def run(self, req: dict, task_id: str | None = None) -> dict:
        t_start = time.perf_counter()
        task_id = task_id or f"task_{datetime.now().strftime('%Y%m%d%H%M%S')}_{uuid.uuid4().hex[:6]}"
        ctx: dict[str, Any] = {"deps": self.deps, "question": req.get("question") or "",
                               "year": req.get("year"), "pointId": req.get("pointId") or "unbound",
                               "sensor": None, "trace": [], "_errors": []}

        # ---- 1. 感知 ----
        perception_info = {"channel": req.get("kind") or "image", "issues": []}
        img = req.get("image")
        try:
            if isinstance(req.get("imageBytes"), (bytes, bytearray)):
                obs = perception.ingest_image(bytes(req["imageBytes"]),
                                              {"lat": req.get("lat"), "lon": req.get("lon"),
                                               "pointId": ctx["pointId"], "source": req.get("source")})
                img = obs["image"]
                ctx["imageQuality"] = obs["quality"]
                perception_info.update({"quality": obs["quality"], "size": obs.get("size")})
            elif isinstance(req.get("videoBytes"), (bytes, bytearray)):
                obs = perception.ingest_video(bytes(req["videoBytes"]),
                                              {"lat": req.get("lat"), "lon": req.get("lon")})
                img = obs.get("image")
                ctx["imageQuality"] = obs.get("quality")
                perception_info.update({"frames": obs.get("frames"), "quality": obs.get("quality")})
            elif isinstance(img, (str, Path)) and Path(img).exists():
                data = Path(img).read_bytes()
                obs = perception.ingest_image(data, {"lat": req.get("lat"), "lon": req.get("lon")})
                img = obs["image"]
                ctx["imageQuality"] = obs["quality"]
                perception_info.update({"quality": obs["quality"], "size": obs.get("size")})
            elif isinstance(img, Image.Image):
                ctx["imageQuality"] = perception.quality(img)
                perception_info["quality"] = ctx["imageQuality"]
        except Exception as e:
            perception_info["issues"].append(f"感知预处理失败：{type(e).__name__}: {e}")
        ctx["image"] = img

        if req.get("sensor"):
            try:
                ctx["sensor"] = perception.ingest_sensor(req["sensor"])
                perception_info["sensor"] = {
                    "series": len(ctx["sensor"].get("series") or []),
                    "features": list((ctx["sensor"].get("features") or {}).keys()),
                    "coverage": ctx["sensor"].get("coverage"),
                    "issues": ctx["sensor"].get("issues") or [],
                }
                if req.get("lat") is None and ctx["sensor"].get("lat") is not None:
                    req["lat"], req["lon"] = ctx["sensor"]["lat"], ctx["sensor"]["lon"]
            except Exception as e:
                perception_info["issues"].append(f"传感器数据清洗失败：{e}")

        # 点位（若前端传了 pointId，则用记忆池里的坐标）
        point = memory.get_point(req["pointId"]) if req.get("pointId") and req["pointId"] != "unbound" else None
        if point and (req.get("lat") is None):
            req["lat"], req["lon"] = point.get("lat"), point.get("lon")
        ctx["lat"], ctx["lon"] = req.get("lat"), req.get("lon")
        ctx["point"] = point

        # ---- 2. 规划 ----
        plan = planner.plan(req, point)
        steps = planner.topological(plan["steps"])
        analysis_id = f"ana_{datetime.now().strftime('%Y%m%d%H%M%S')}_{uuid.uuid4().hex[:4]}"
        ctx["analysisId"] = analysis_id
        memory.save_task({"id": task_id, "point_id": ctx["pointId"], "kind": plan["kind"],
                          "status": "running", "question": ctx["question"],
                          "plan": steps, "state": {"ctxKeys": []}})

        # ---- 3. 调度执行 ----
        trace = []
        done: dict[str, dict] = {}
        for i, st in enumerate(steps, 1):
            deps_ok = all(d in done for d in st["deps"])
            if not deps_ok:
                trace.append({"step": i, "id": st["id"], "tool": st["tool"], "label": st["label"],
                              "thought": THOUGHTS.get(st["tool"], ""), "action": st["tool"],
                              "observation": f"前置未完成（{st['deps']}），跳过", "ok": False,
                              "skipped": True, "ms": 0})
                continue
            ret = self.registry.call(st["tool"], ctx)
            if ret["ok"]:
                ctx[st["tool"]] = ret["result"]
                done[st["id"]] = ret["result"]
                obs = _observe(st["tool"], ret["result"])
            else:
                obs = f"失败：{ret.get('error')}"
                if self.registry.get(st["tool"]) and self.registry.get(st["tool"]).optional:
                    ctx[st["tool"]] = {"_failed": ret.get("error")}
            trace.append({"step": i, "id": st["id"], "tool": st["tool"], "label": st["label"],
                          "thought": THOUGHTS.get(st["tool"], ""), "action": st["tool"],
                          "observation": obs, "ok": ret["ok"], "skipped": False,
                          "ms": ret.get("ms"), "attempts": ret.get("attempts"),
                          "error": ret.get("error")})
            memory.save_task({"id": task_id, "point_id": ctx["pointId"], "kind": plan["kind"],
                              "status": "running", "question": ctx["question"], "plan": steps,
                              "state": {"done": list(done), "lastStep": st["id"]},
                              "created_at": datetime.now().isoformat(timespec="seconds")})

        # ---- 4. 汇总研判 ----
        result = self._assemble(ctx)

        # ---- 5. 反思 ----
        aud = reflection.audit(ctx)
        samples = reflection.record_samples(analysis_id, ctx["pointId"], ctx, aud)

        # ---- 6. 闭环：工单 / 报告 / 记忆 ----
        review = None
        if (ctx.get("review_ticket") or {}).get("needed"):
            review = memory.add_review(analysis_id, ctx["pointId"],
                                       "；".join(ctx.get("_reviewReasons") or []),
                                       {"result": result, "trace": trace,
                                        "reflection": aud})
            result["review"] = review
            memory.remember("review_open", review["id"], review["reason"], ctx["pointId"])

        summary = self._summary(ctx, result, aud)
        verdict = result.get("priority", {}).get("label") or (
            (ctx.get("bleach_classify") or {}).get("labelCn") or "已完成研判")
        score = result.get("priority", {}).get("score")
        memory.save_analysis({"id": analysis_id, "obs_id": req.get("obsId"),
                              "point_id": ctx["pointId"], "verdict": verdict, "score": score,
                              "result": result, "trace": trace, "reflection": aud,
                              "summary": summary})
        memory.save_task({"id": task_id, "point_id": ctx["pointId"], "kind": plan["kind"],
                          "status": "done", "question": ctx["question"], "plan": steps,
                          "state": {"done": list(done), "analysisId": analysis_id},
                          "created_at": datetime.now().isoformat(timespec="seconds")})

        return {
            "ok": True,
            "taskId": task_id,
            "analysisId": analysis_id,
            "agent": {"name": "CoralReefGuardAgent", "version": "1.0.0",
                      "mode": "react-plan-execute-reflect",
                      "tools": len(self.registry.names())},
            "perception": perception_info,
            "point": (ctx.get("point_bind") or {}).get("site") or None,
            "pointBinding": {k: (ctx.get("point_bind") or {}).get(k)
                             for k in ("bound", "level", "distanceKm", "note")},
            "plan": {"kind": plan["kind"], "steps": [s["id"] for s in steps],
                     "skipped": plan.get("skipped") or [], "reasoning": plan.get("reasoning") or []},
            "trace": trace,
            "result": result,
            "appPayload": self._app_payload(result, ctx),
            "reflection": aud,
            "review": review,
            "alerts": result.get("alerts") or [],
            "report": result.get("report") or {},
            "summary": summary,
            "samples": samples,
            "totalMs": round((time.perf_counter() - t_start) * 1000, 1),
            "disclaimer": config.DISCLAIMER,
        }

    # ------------------------------------------------------------ 组装
    def _assemble(self, ctx: dict) -> dict:
        cover = (ctx.get("segment_cover") or {}).get("cover") or {}
        bl = ctx.get("bleach_classify") or {}
        sp = ctx.get("species_identify") or {}
        th = ctx.get("thermal_stress") or {}
        gb = ctx.get("gb_grade") or {}
        pri = ctx.get("priority_rank") or {}
        al = ctx.get("alert_dispatch") or {}
        kb = ctx.get("kb_retrieve") or {}
        rp = ctx.get("report_generate") or {}
        mem = ctx.get("memory_recall") or {}
        return {
            "cover": cover,
            "groups": (ctx.get("segment_cover") or {}).get("groups") or {},
            "bleaching": bl,
            "bleachGrade": ctx.get("bleach_grade") or {},
            "healthComposition": (ctx.get("bleach_grade") or {}).get("healthComposition") or ctx.get("_healthComposition") or {},
            "cots": ctx.get("cots_detect") or {},
            "species": sp,
            "thermal": th,
            "gb": gb,
            "priority": pri,
            "alerts": al.get("alerts") or [],
            "alertThresholds": al.get("thresholds") or {},
            "citations": kb.get("citations") or [],
            "kbHits": kb.get("hits") or [],
            "report": rp,
            "history": mem.get("pointContext") or {},
            "captureQuality": ctx.get("quality_gate") or {},
            "enhancement": ctx.get("enhance_image") or {},
        }

    @staticmethod
    def _deployment_view(ctx: dict, result: dict) -> dict | None:
        """APP 旧气候卡依赖 deployment（历史热压力档案），用 39 点位年度序列派生同形数据。"""
        f = (result.get("thermal") or {}).get("forecast") or {}
        hist = f.get("history") or {}
        series = hist.get("series") or []
        if not f.get("available"):
            return {"ok": False, "error": (result.get("thermal") or {}).get("reason") or "无热压力档案"}
        alert_years, severe_years = [], []
        for row in series:
            dhw = row.get("dhwMax") or 0
            if dhw >= 4 or (row.get("daysDhw4") or 0) > 0:
                alert_years.append(row.get("year"))
            if dhw >= 8 or (row.get("daysDhw8") or 0) > 0:
                severe_years.append(row.get("year"))
        n = len(series)
        freq = (len(alert_years) / n) if n else 0.0
        peak = f.get("peakMonth")
        avoid = sorted({((peak or 7) + d - 1) % 12 + 1 for d in (-1, 0, 1)}) if peak else []
        site = (ctx.get("point") or {}) or {}
        return {
            "ok": True, "source": "agent_sites",
            "siteName": site.get("nameCn") or site.get("name") or "",
            "nYears": n, "alertYears": alert_years, "severeYears": severe_years,
            "avoidMonths": sorted(set(avoid)),
            "riskLevel": "high" if freq >= 0.5 else ("medium" if freq > 0 else "low"),
        }

    @staticmethod
    def _save_count_overlay(img, boxes: list) -> str:
        """把 YOLO 检测框画到原图上，存为静态文件，返回前端可访问 URL。

        画框含：半透明彩色矩形 + 序号 + 置信度，用户可在 APP 上直接核对每个框。
        失败时返回空串（不影响计数主结果）。
        """
        import time as _time
        from pathlib import Path as _Path
        from PIL import ImageDraw, ImageFont
        scripts = _Path(__file__).resolve().parent.parent
        out_dir = scripts.parent / "web" / "reports"
        out_dir.mkdir(parents=True, exist_ok=True)
        name = f"count_overlay_{int(_time.time()*1000)}.png"
        out = out_dir / name
        canvas = img.convert("RGB").copy()
        d = ImageDraw.Draw(canvas, "RGBA")
        palette = [(255, 82, 82, 220), (66, 165, 245, 220), (255, 193, 7, 220),
                   (102, 187, 106, 220), (171, 71, 188, 220)]
        try:
            font = ImageFont.truetype("arial.ttf", 16)
        except Exception:
            font = ImageFont.load_default()
        for i, b in enumerate(boxes, 1):
            color = palette[(i - 1) % len(palette)]
            x0, y0 = int(b.get("x0", 0)), int(b.get("y0", 0))
            x1, y1 = int(b.get("x1", 0)), int(b.get("y1", 0))
            d.rectangle([x0, y0, x1, y1], outline=color, width=3)
            d.rectangle([x0, y0, x1, y1], fill=(color[0], color[1], color[2], 28))
            label = f"#{i} {float(b.get('confidence', 0)):.2f}"
            tw = d.textlength(label, font=font)
            ly = y0 - 20 if y0 >= 20 else y0 + 2
            d.rectangle([x0 - 2, ly - 2, x0 + tw + 6, ly + 18], fill=(10, 20, 35, 210))
            d.text((x0 + 2, ly), label, fill=(255, 255, 255, 255), font=font)
        canvas.save(out, "PNG")
        return "/reports/" + name

    def _app_payload(self, result: dict, ctx: dict) -> dict:
        """与原有 /analyze 同形，保证 APP 前端零改动即可显示。"""
        cover = result.get("cover") or {}
        f = (result.get("thermal") or {}).get("forecast") or {}
        sp = result.get("species") or {}
        t1 = sp.get("top1") or {}
        gb = result.get("gb") or {}
        pri = result.get("priority") or {}
        rp = result.get("report") or {}
        clim = (gb.get("climateResilience") or {}) if isinstance(gb, dict) else {}

        # 珊瑚个体计数（P3 附加能力）：appPayload 过去写死 None，
        # 导致即便权重已加载，APP 也永远看不到个体数。这里真正调用一次。
        coral_count = None
        img = ctx.get("image")
        if img is not None:
            try:
                import sys as _sys
                from pathlib import Path as _Path
                _scripts = _Path(__file__).resolve().parent.parent
                if str(_scripts) not in _sys.path:
                    _sys.path.insert(0, str(_scripts))
                import count_coral_yolo as _CC
                global _AGENT_COUNTER
                if "_AGENT_COUNTER" not in globals():
                    _AGENT_COUNTER = _CC.CoralCounter() if _CC.WEIGHTS.exists() else False
                if _AGENT_COUNTER:
                    coral_count = _AGENT_COUNTER.count(img)
                    # 生成画框叠加图：让用户能在原图上直接验证每个检测框（对错一目了然）
                    if coral_count and coral_count.get("boxes"):
                        try:
                            overlay_url = self._save_count_overlay(img, coral_count["boxes"])
                            if overlay_url:
                                coral_count["overlayUrl"] = overlay_url
                        except Exception as oe:
                            coral_count["overlayError"] = f"{type(oe).__name__}: {oe}"
            except Exception as e:
                coral_count = {"count": None, "error": f"{type(e).__name__}: {e}"}
        # APP 原有「综合研判」卡片需要的字段，用 Agent 侧同源数据补齐
        restoration = dict(pri or {})
        restoration.setdefault("priority", pri.get("label"))
        restoration.setdefault("recovery", {"score": clim.get("recoveryPotential")})
        restoration.setdefault("urgency", {"score": clim.get("stressScore")})
        restoration.setdefault("seedlingSuitability", clim.get("recoveryPotential"))
        restoration.setdefault("deploymentAdvice", {"verdict": (f.get("deploymentWindow") or {}).get("recommended")})
        restoration.setdefault("actions", (pri.get("actions") or []))
        restoration.setdefault("reasoning", pri.get("reasoning"))
        restoration.setdefault("report", rp.get("report") or "")
        restoration.setdefault("reportEn", rp.get("reportEn") or "")
        return {
            "success": True,
            "cover": cover,
            "groups": result.get("groups") or {},
            "topClasses": ((ctx.get("segment_cover") or {}).get("topClasses") or []),
            "enhanced": False,
            "bleaching": result.get("bleaching") or {},
            "coralRegion": {
                "reliable": bool(t1),
                # 属级 top 以种级 top1 的属为准，避免"属级说 A、种级说 B"两套结论打架；
                # 原始 BioCLIP 属分布保留在 genusTopRaw 供追溯。
                "top": ([{"genus": t1.get("genus"), "confidence": t1.get("genusProb") or 0.5}]
                        if t1.get("genus") else (sp.get("genusTop") or [])),
                "genusTopRaw": (sp.get("genusTop") or []),
                "species": [{"scientificName": s.get("scientificName"), "nameCn": s.get("nameCn"),
                             "confidence": s.get("displayConfidence") if s.get("displayConfidence") is not None else s.get("confidence")}
                            for s in (sp.get("top5") or [])],
                "level": sp.get("level"),
            },
            "coralCount": coral_count,
            # 多源融合的健康构成（活/部分白化/完全白化/死亡，四项自洽=100%）
            "healthComposition": result.get("healthComposition") or {},
            "captureQuality": result.get("captureQuality") or {},
            "climate": ({"ok": True, "year": f.get("year"), "dhwMax": f.get("dhwMax"),
                         "baa": f.get("baaMax"), "baaLabel": f.get("baaLabel") or f.get("level"),
                         "daysDhwGe4": f.get("daysDhw4"), "daysDhwGe8": f.get("daysDhw8"),
                         "gridCell": {"lat": ctx.get("lat"), "lon": ctx.get("lon")},
                         "queryPoint": f.get("queryPoint"),
                         "anomalyNote": f.get("anomalyNote") or "",
                         "peakDate": f.get("peakDate") or "",
                         # 透传真实数据源与实时标记（NOAA 官方 / 卫星 SST 重算），不再写死
                         "source": f.get("source") or "NOAA CRW（实时查询）",
                         "live": bool((result.get("thermal") or {}).get("live")),
                         "anomalyVsOtherYears": f.get("anomalyVsHistory"),
                         "verdict": f.get("level") or f.get("baaLabel")} if f.get("available") else
                        {"ok": False, "error": (result.get("thermal") or {}).get("reason")}),
            "deployment": self._deployment_view(ctx, result),
            "gbAssessment": result.get("gb") or {},
            "restoration": restoration,
            "species": sp,
            "priority": result.get("priority") or {},
            "alerts": result.get("alerts") or [],
            "reflection": ctx.get("_reflection"),
            "disclaimer": config.DISCLAIMER,
        }

    @staticmethod
    def _summary(ctx: dict, result: dict, aud: dict) -> str:
        parts = []
        c = result.get("cover") or {}
        if c:
            parts.append(f"活珊瑚覆盖 {float(c.get('alivePct') or 0):.1%}、白化 {float(c.get('bleachedPct') or 0):.1%}、"
                         f"死亡 {float(c.get('deadPct') or 0):.1%}")
        bl = result.get("bleaching") or {}
        if bl.get("labelCn"):
            parts.append(f"白化判读「{bl['labelCn']}」（置信 {float(bl.get('confidence') or 0):.0%}）")
        t1 = (result.get("species") or {}).get("top1") or {}
        if t1:
            parts.append(f"最可能种：{t1.get('nameCn')} *{t1.get('scientificName')}*"
                         f"（{float(t1.get('confidence') or 0):.0%}）")
        f = (result.get("thermal") or {}).get("forecast") or {}
        if f.get("available"):
            parts.append(f"{f.get('year')} 年 DHW 峰值 {f.get('dhwMax')}（{f.get('level')}）")
        pri = result.get("priority") or {}
        if pri.get("score") is not None:
            parts.append(f"投放优先级「{pri.get('label')}」{pri.get('score')} 分"
                         f"（主导因子：{pri.get('dominantFactor')}）")
        if result.get("alerts"):
            parts.append(f"触发 {len(result['alerts'])} 条告警")
        if not parts:
            parts.append("本轮未取得有效结论")
        tail = "" if aud.get("passed") else "；注意：" + "；".join(i["msg"] for i in aud.get("issues", [])[:2])
        return "；".join(parts) + tail + "。"

    # ------------------------------------------------------------ 续跑
    def resume(self, task_id: str) -> dict:
        t = memory.get_task(task_id)
        if not t:
            return {"ok": False, "error": "任务不存在"}
        state = t.get("state") or {}
        done = set(state.get("done") or [])
        return {"ok": True, "taskId": task_id, "status": t.get("status"),
                "plan": t.get("plan") or [], "done": sorted(done),
                "pending": [s.get("id") for s in (t.get("plan") or []) if s.get("id") not in done],
                "note": "已完成子任务不会重复计算；调用 /agent/v2/analyze 并带同一 taskId 可继续"}
