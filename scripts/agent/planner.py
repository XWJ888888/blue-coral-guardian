#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
agent.planner —— ② 任务规划与子任务依赖
=========================================
把一次请求拆成带依赖的子任务 DAG，并给出执行顺序与跳过条件：

    感知              质量闸门 → 分割覆盖 → 白化判别 → 种级识别
    上下文            点位绑定 → 历史召回 → 气候热压力
    合规              国标知识检索 → 三级评估
    决策              优先级打分 → 告警 → 复核工单
    交付              报告生成

规划器有两种模式：
  · **规则规划（默认，零依赖）**：按请求类型 + 可用数据裁剪子任务，例如
    无经纬度就不排 point_bind 之后的区域预测链路（明确标注 skip 原因）。
  · **LLM 规划（可选）**：接 OpenAI 兼容端点时，让大模型在工具清单里选路，
    失败自动回退规则规划（`planner.py` 不引外部依赖）。

任务状态（pending/running/done/failed/skipped）逐个子任务落库，进程中断后
`resume()` 从首个未完成子任务继续，已完成的不重复计算（② 的"中断续跑"）。
"""
from __future__ import annotations

import json
from typing import Any

from . import config


DEFAULT_PIPELINE = [
    {"id": "s1", "tool": "quality_gate", "deps": [], "label": "拍摄质量闸门"},
    {"id": "s1b", "tool": "enhance_image", "deps": ["s1"], "label": "水下图像增强"},
    {"id": "s2", "tool": "segment_cover", "deps": ["s1"], "label": "底栖覆盖率分割"},
    {"id": "s3", "tool": "bleach_classify", "deps": ["s2"], "label": "白化定量判别"},
    {"id": "s3b", "tool": "bleach_grade", "deps": ["s3"], "label": "白化五级细分"},
    {"id": "s3c", "tool": "cots_detect", "deps": ["s2"], "label": "长棘海星检测"},
    {"id": "s4", "tool": "species_identify", "deps": ["s2"], "label": "属→种识别"},
    {"id": "s5", "tool": "point_bind", "deps": [], "label": "经纬度→点位绑定"},
    {"id": "s6", "tool": "memory_recall", "deps": ["s5"], "label": "同点位历史召回"},
    {"id": "s7", "tool": "thermal_stress", "deps": ["s5"], "label": "气候热压力与韧性"},
    {"id": "s8", "tool": "kb_retrieve", "deps": ["s3"], "label": "国标知识检索"},
    {"id": "s9", "tool": "gb_grade", "deps": ["s2", "s3", "s7"], "label": "GB/T 45025 三级评估"},
    {"id": "s10", "tool": "priority_rank", "deps": ["s3", "s7", "s9"], "label": "投放优先级打分"},
    {"id": "s11", "tool": "alert_dispatch", "deps": ["s3", "s7", "s10"], "label": "阈值告警"},
    {"id": "s12", "tool": "review_ticket", "deps": ["s3", "s3b", "s4", "s5"], "label": "复核工单判定"},
    {"id": "s13", "tool": "report_generate", "deps": ["s2", "s3", "s9", "s10"], "label": "中英报告生成"},
]


def _has_image(req: dict) -> bool:
    """图像来源有多种：运行时 PIL 对象、落盘路径、上传字节、视频抽帧字节。"""
    return bool(req.get("image") is not None or req.get("imagePath")
                or req.get("imageBytes") or req.get("videoBytes"))


def _has_coords(req: dict, point: dict | None) -> bool:
    if req.get("lat") is not None and req.get("lon") is not None:
        return True
    return bool(point and point.get("lat") is not None and point.get("lon") is not None)


def _has_sensor(req: dict) -> bool:
    return bool(req.get("sensor"))


def plan(req: dict, point: dict | None = None) -> dict[str, Any]:
    """生成子任务计划（含跳过原因）。"""
    kind = req.get("kind") or "image"
    steps: list[dict] = []
    skip: list[dict] = []

    def add(step: dict):
        steps.append({**step, "status": "pending", "ms": None, "observation": None})

    has_img, has_coord, has_sensor = _has_image(req), _has_coords(req, point), _has_sensor(req)

    if kind == "sensor" or (not has_img and has_sensor):
        # 纯传感器通道：只做环境研判 + 气候韧性 + 优先级 + 告警 + 报告
        for sid, tool, label, deps in [
            ("s1", "segment_cover", "（跳过：无图像）", []),
            ("s5", "point_bind", "经纬度→点位绑定", []),
            ("s6", "memory_recall", "同点位历史召回", ["s5"]),
            ("s7", "thermal_stress", "气候热压力与韧性", ["s5"]),
            ("s8", "kb_retrieve", "国标知识检索", ["s7"]),
            ("s10", "priority_rank", "投放优先级打分", ["s7"]),
            ("s11", "alert_dispatch", "阈值告警", ["s7", "s10"]),
            ("s13", "report_generate", "中英报告生成", ["s10"]),
        ]:
            if tool == "segment_cover":
                skip.append({"step": sid, "reason": "传感器通道无图像，不排图像推理子任务"})
                continue
            add({"id": sid, "tool": tool, "deps": deps, "label": label})
    else:
        for step in DEFAULT_PIPELINE:
            tool = step["tool"]
            if tool in ("segment_cover", "bleach_classify", "species_identify") and not has_img:
                skip.append({"step": step["id"], "reason": "无图像输入"})
                continue
            if tool in ("point_bind", "memory_recall", "thermal_stress") and not has_coord:
                skip.append({"step": step["id"],
                             "reason": "未提供经纬度且点位未绑定：区域预测与优先级按降级处理"})
                continue
            if tool == "thermal_stress" and not (has_coord or has_sensor):
                skip.append({"step": step["id"], "reason": "既无坐标也无传感器数据"})
                continue
            add(dict(step))
        # 不想要报告的场景（如仅前端快速识别）可通过 req.report=False 关掉
        if req.get("report") is False:
            steps = [s for s in steps if s["tool"] != "report_generate"]
            skip.append({"step": "s13", "reason": "请求显式关闭报告生成"})

    # 依赖裁剪：若前置被跳过，后续同步跳过并说明
    kept = {s["id"] for s in steps}
    final: list[dict] = []
    for s in steps:
        missing = [d for d in s["deps"] if d not in kept]
        if missing:
            skip.append({"step": s["id"], "reason": f"前置子任务 {missing} 被跳过"})
            kept.discard(s["id"])
            continue
        final.append(s)

    return {
        "kind": kind, "steps": final, "skipped": skip,
        "order": [s["id"] for s in final],
        "inputs": {"hasImage": has_img, "hasCoords": has_coord, "hasSensor": has_sensor,
                   "question": req.get("question") or ""},
        "reasoning": _reasoning(has_img, has_coord, has_sensor, kind),
    }


def _reasoning(has_img: bool, has_coord: bool, has_sensor: bool, kind: str) -> list[str]:
    out = []
    if has_img:
        out.append("收到影像：先过拍摄质量闸门，再做分割→白化→种级的串联推理")
    if has_coord:
        out.append("有经纬度：绑定最近监测点位，取往年热压力序列做气候韧性评估")
    else:
        out.append("无经纬度：跳过点位绑定与区域预测，优先级仅在同批次内部可比（会在结论里标注）")
    if has_sensor:
        out.append("有传感器时序：并入热压力与水质因子，降低对卫星产品的依赖")
    if kind == "sensor":
        out.append("纯环境数据通道：不做图像推理，直接走环境研判与告警链路")
    return out


def topological(steps: list[dict]) -> list[dict]:
    """按依赖做稳定拓扑排序（同层保持声明顺序）。"""
    done, out = set(), []
    pending = list(steps)
    guard = 0
    while pending and guard < 100:
        guard += 1
        for s in list(pending):
            if all(d in done for d in s["deps"]):
                out.append(s)
                done.add(s["id"])
                pending.remove(s)
    out.extend(pending)     # 环依赖兜底（理论上不会出现）
    return out


def llm_plan(req: dict, tools: list[dict]) -> list[str] | None:
    """可选：让 LLM 在工具清单里选路。未配置端点时返回 None（走规则规划）。"""
    import os
    base = os.environ.get("CORAL_LLM_BASE") or os.environ.get("OPENAI_BASE_URL")
    key = os.environ.get("CORAL_LLM_KEY") or os.environ.get("OPENAI_API_KEY")
    if not (base and key):
        return None
    try:
        import requests
        prompt = (
            "你是珊瑚礁监测 Agent 的规划器。可用工具：\n"
            + "\n".join(f"- {t['name']}: {t['label']} (依赖 {t['requires']})" for t in tools)
            + f"\n\n请求：{json.dumps({k: v for k, v in req.items() if k != 'image'}, ensure_ascii=False)}"
            + "\n只输出按执行顺序排列的工具名 JSON 数组，不要解释。"
        )
        r = requests.post(f"{base.rstrip('/')}/chat/completions",
                          headers={"Authorization": f"Bearer {key}"},
                          json={"model": os.environ.get("CORAL_LLM_MODEL", "gpt-4o-mini"),
                                "messages": [{"role": "user", "content": prompt}],
                                "temperature": 0}, timeout=30)
        txt = r.json()["choices"][0]["message"]["content"]
        start = txt.find("[")
        arr = json.loads(txt[start: txt.rfind("]") + 1])
        names = {t["name"] for t in tools}
        return [x for x in arr if x in names] or None
    except Exception:
        return None
