"""
LLM 编排中枢（Agentic Orchestrator）
============================================================
在原有「模型并行推理 → 硬编码规则汇总」之上，增加一层**置信度驱动的动态调度**：

    专家并行推理
        │
        ├─ 高置信且共识 ────────────────► 直接采信（route=accept）
        ├─ 模型分歧 / 置信不足 ──────────► VLM 二次判读（route=vlm_review）
        │                                   ├─ VLM 给出明确结论 ─► 采纳（route=vlm_resolved）
        │                                   └─ VLM 仍不确定 ─────► 人工复核（route=human_review）
        └─ 图像质量闸门失败 ─────────────► 短路拒绝（route=reject）

设计原则：
  1. **只增不破**：不改动 serve_fusion.py 的任何既有字段与端点；本模块是可选叠加层。
  2. **优雅降级**：VLM / LLM 未配置时自动退回规则仲裁，链路永远不断。
  3. **全程可追溯**：每一步路由决策写入 trace，供 /health 与报告解释"为什么这么判"。
  4. **零依赖可导入**：未装 torch / 未配 LLM 时也能 import 并做单元测试。

VLM 接入支持三种后端（按优先级）：
  · "http"    —— 兼容 OpenAI Chat Completions 的本地/云端 VLM（如 vLLM 起的 Qwen2.5-VL）
  · "function"—— 直接注入一个可调用函数（便于测试 / 进程内模型）
  · "rule"    —— 无 VLM 时用置信度规则兜底（默认，保证开箱可用）
"""
from __future__ import annotations

import base64
import io
import json
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

# ----------------------------- 可调阈值（环境变量覆盖） -----------------------------
def _envf(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, str(default)))
    except (TypeError, ValueError):
        return default


THRESHOLDS = {
    # 白化主模型高置信门槛：低于此值不直接采信
    "bleach_accept": _envf("ORCH_BLEACH_ACCEPT", 0.80),
    # 白化分歧时，副模型置信度高于此值视为"强异议"，必须升级 VLM
    "bleach_strong_conflict": _envf("ORCH_STRONG_CONFLICT", 0.75),
    # 属识别高置信门槛：BioCLIP 零样本普遍偏低，默认放松
    "genus_accept": _envf("ORCH_GENUS_ACCEPT", 0.55),
    # VLM 判读后，最低采信置信度
    "vlm_accept": _envf("ORCH_VLM_ACCEPT", 0.70),
    # 覆盖率短路：活珊瑚+白化+死亡 占比低于此值认为无有效珊瑚主体
    "min_coral_cover": _envf("ORCH_MIN_COVER", 0.005),
}

ROUTE_ACCEPT = "accept"
ROUTE_VLM_REVIEW = "vlm_review"
ROUTE_VLM_RESOLVED = "vlm_resolved"
ROUTE_HUMAN_REVIEW = "human_review"
ROUTE_REJECT = "reject"


@dataclass
class Decision:
    """单条路由决策。"""
    stage: str
    route: str
    reason: str
    confidence: float = 0.0
    detail: dict[str, Any] = field(default_factory=dict)
    elapsed_ms: float = 0.0


@dataclass
class OrchestrationResult:
    """编排结果：包含最终结论 + 全部决策轨迹。"""
    route: str
    need_review: bool
    final_bleaching: dict[str, Any] | None
    final_genus: dict[str, Any] | None
    trace: list[Decision] = field(default_factory=list)
    vlm_used: bool = False
    total_ms: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "route": self.route,
            "needReview": self.need_review,
            "bleaching": self.final_bleaching,
            "genus": self.final_genus,
            "orchestration": {
                "vlmUsed": self.vlm_used,
                "totalMs": round(self.total_ms, 1),
                "trace": [
                    {
                        "stage": d.stage, "route": d.route, "reason": d.reason,
                        "confidence": round(d.confidence, 4),
                        "elapsedMs": round(d.elapsed_ms, 1),
                        **({"detail": d.detail} if d.detail else {}),
                    }
                    for d in self.trace
                ],
            },
        }


# ----------------------------- VLM 判读后端 -----------------------------
class VLMReviewer:
    """对分歧样本做二次判读。支持 http / function / rule 三种后端。"""

    SYSTEM_PROMPT = (
        "你是珊瑚礁生态专家。根据水下照片判断珊瑚白化状态，"
        "只能从 healthy / bleached / dead 中选择一个，并给出 0-1 的置信度。"
        "只输出 JSON：{\"label\": \"...\", \"confidence\": 0.0-1.0, \"reason\": \"简短依据\"}。"
        "水下光照偏蓝、轻微白边不代表白化；大片纯白且失去纹理才是白化。"
    )

    def __init__(self, backend: str | None = None):
        self.backend = backend or os.environ.get("ORCH_VLM_BACKEND", "rule")
        self._fn: Callable[[Any, str], dict] | None = None
        self.base_url = os.environ.get("ORCH_VLM_URL", "http://127.0.0.1:8001/v1")
        self.model = os.environ.get("ORCH_VLM_MODEL", "Qwen2.5-VL-3B-Instruct")
        self.timeout = _envf("ORCH_VLM_TIMEOUT", 30.0)

    def set_function(self, fn: Callable[[Any, str], dict]) -> None:
        """注入进程内判读函数（测试或本地模型用）。签名 fn(image, prompt) -> dict。"""
        self._fn = fn
        self.backend = "function"

    @staticmethod
    def _img_to_data_url(img) -> str:
        buf = io.BytesIO()
        img.convert("RGB").save(buf, format="JPEG", quality=85)
        b64 = base64.b64encode(buf.getvalue()).decode("ascii")
        return f"data:image/jpeg;base64,{b64}"

    @staticmethod
    def _parse_json(text: str) -> dict:
        """从模型回复里稳健抽取 JSON（容忍 ```json 包裹与前后缀）。"""
        text = text.strip()
        if text.startswith("```"):
            text = text.split("```", 2)[1]
            if text.lower().startswith("json"):
                text = text[4:]
        start, end = text.find("{"), text.rfind("}")
        if start >= 0 and end > start:
            try:
                return json.loads(text[start:end + 1])
            except json.JSONDecodeError:
                pass
        return {}

    def review(self, img, question: str | None = None) -> dict[str, Any]:
        """返回 {label, confidence, reason, backend}；失败时 confidence=0。"""
        prompt = question or (
            "这张水下照片里的珊瑚是健康的、白化的还是死亡的？"
            "注意区分水下偏蓝光照与真正的白化。"
        )
        if self.backend == "function" and self._fn is not None:
            try:
                r = self._fn(img, prompt)
                return self._normalize(r, "function")
            except Exception as e:
                return self._fail(f"function VLM 调用失败：{e}")
        if self.backend == "http":
            try:
                import urllib.request
                payload = {
                    "model": self.model,
                    "messages": [
                        {"role": "system", "content": self.SYSTEM_PROMPT},
                        {"role": "user", "content": [
                            {"type": "text", "text": prompt},
                            {"type": "image_url", "image_url": {"url": self._img_to_data_url(img)}},
                        ]},
                    ],
                    "temperature": 0.0,
                    "max_tokens": 128,
                }
                req = urllib.request.Request(
                    f"{self.base_url.rstrip('/')}/chat/completions",
                    data=json.dumps(payload).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                )
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                text = data["choices"][0]["message"]["content"]
                return self._normalize(self._parse_json(text), "http")
            except Exception as e:
                return self._fail(f"HTTP VLM 调用失败：{e}")
        # rule：无 VLM 时不做臆断，直接返回不确定，触发人工复核
        return {
            "label": None, "confidence": 0.0,
            "reason": "未配置 VLM 判读后端，分歧样本转人工复核",
            "backend": "rule",
        }

    @staticmethod
    def _normalize(r: dict, backend: str) -> dict[str, Any]:
        label = str(r.get("label", "")).strip().lower()
        aliases = {
            "healthy": "healthy", "健康": "healthy", "coral": "healthy",
            "bleached": "bleached", "白化": "bleached", "coral_bl": "bleached",
            "dead": "dead", "死亡": "dead",
        }
        label = aliases.get(label)
        try:
            conf = float(r.get("confidence", 0))
        except (TypeError, ValueError):
            conf = 0.0
        return {
            "label": label,
            "confidence": max(0.0, min(1.0, conf)),
            "reason": str(r.get("reason", ""))[:200],
            "backend": backend,
        }

    @staticmethod
    def _fail(reason: str) -> dict[str, Any]:
        return {"label": None, "confidence": 0.0, "reason": reason, "backend": "error"}


# ----------------------------- 编排主流程 -----------------------------
class CoralOrchestrator:
    """
    编排中枢。输入是 serve_fusion 已有的分析结果字典（分段/白化/属识别），
    输出带路由决策的最终结论；不重新跑模型，纯决策层，可独立测试。
    """

    def __init__(self, reviewer: VLMReviewer | None = None):
        self.reviewer = reviewer or VLMReviewer()
        self.thresholds = dict(THRESHOLDS)

    def orchestrate(
        self,
        analysis: dict[str, Any],
        img=None,
        quality_gate: dict[str, Any] | None = None,
    ) -> OrchestrationResult:
        t0 = time.perf_counter()
        trace: list[Decision] = []

        # ---- 阶段 0：质量闸门短路 ----
        if quality_gate and quality_gate.get("pass") is False:
            trace.append(Decision(
                "quality_gate", ROUTE_REJECT,
                quality_gate.get("reason", "图像质量不达标"),
                detail={"grade": quality_gate.get("grade")},
            ))
            return OrchestrationResult(
                ROUTE_REJECT, True, None, None, trace,
                vlm_used=False, total_ms=(time.perf_counter() - t0) * 1000,
            )

        bl = analysis.get("bleaching") or {}
        cover = analysis.get("cover") or {}
        coral_region = analysis.get("coralRegion") or {}

        # ---- 阶段 1：白化共识判定 ----
        bl_route, bl_decision = self._judge_bleaching(bl)
        trace.append(bl_decision)

        # ---- 阶段 2：属识别置信度判定 ----
        genus_route, genus_decision = self._judge_genus(coral_region)
        trace.append(genus_decision)

        final_bleaching = dict(bl) if bl else None
        final_genus = dict(coral_region) if coral_region else None
        vlm_used = False
        need_review = False

        # ---- 阶段 3：需要仲裁时调 VLM ----
        if bl_route in (ROUTE_VLM_REVIEW, ROUTE_HUMAN_REVIEW):
            if img is not None:
                t1 = time.perf_counter()
                vlm = self.reviewer.review(img)
                elapsed = (time.perf_counter() - t1) * 1000
                vlm_used = self.reviewer.backend in ("http", "function")
                if vlm["label"] and vlm["confidence"] >= self.thresholds["vlm_accept"]:
                    # VLM 给出明确结论 → 采纳并写回
                    if final_bleaching is None:
                        final_bleaching = {}
                    final_bleaching["label"] = vlm["label"]
                    final_bleaching["labelCn"] = {"healthy": "健康", "bleached": "白化",
                                                  "dead": "死亡"}.get(vlm["label"], vlm["label"])
                    final_bleaching["confidence"] = round(vlm["confidence"], 6)
                    final_bleaching["reliable"] = True
                    final_bleaching["adjudicatedBy"] = f"vlm:{vlm['backend']}"
                    trace.append(Decision(
                        "vlm_adjudication", ROUTE_VLM_RESOLVED,
                        f"VLM 判读为「{final_bleaching['labelCn']}」"
                        f"（{vlm['confidence']:.0%}），{vlm['reason']}",
                        confidence=vlm["confidence"],
                        detail=vlm, elapsed_ms=elapsed,
                    ))
                else:
                    need_review = True
                    trace.append(Decision(
                        "vlm_adjudication", ROUTE_HUMAN_REVIEW,
                        vlm["reason"] or "VLM 未能给出明确结论，转人工复核",
                        confidence=vlm["confidence"],
                        detail=vlm, elapsed_ms=elapsed,
                    ))
            else:
                need_review = True
                trace.append(Decision(
                    "vlm_adjudication", ROUTE_HUMAN_REVIEW,
                    "需要仲裁但未提供图像，转人工复核",
                ))

        if genus_route == ROUTE_HUMAN_REVIEW:
            need_review = True

        # ---- 阶段 4：最终路由 ----
        if need_review:
            route = ROUTE_HUMAN_REVIEW
        elif bl_route == ROUTE_ACCEPT and genus_route in (ROUTE_ACCEPT, ROUTE_VLM_REVIEW):
            route = ROUTE_ACCEPT
        else:
            route = ROUTE_ACCEPT  # 白化可接受即给结论，属识别只是附带信息

        total_ms = (time.perf_counter() - t0) * 1000
        return OrchestrationResult(
            route, need_review, final_bleaching, final_genus, trace,
            vlm_used=vlm_used, total_ms=total_ms,
        )

    # --------------------------------------------------------------
    def _judge_bleaching(self, bl: dict[str, Any]) -> tuple[str, Decision]:
        if not bl or not bl.get("label"):
            return ROUTE_HUMAN_REVIEW, Decision(
                "bleaching", ROUTE_HUMAN_REVIEW, "白化分类模型未给出结论",
            )
        def _f(v):
            if v is None:
                return 0.0
            try:
                x = float(v)
                return x if x == x and abs(x) != float("inf") else 0.0
            except (TypeError, ValueError):
                return 0.0

        conf = _f(bl.get("confidence"))
        consensus = bl.get("consensus") or {}
        agree = consensus.get("agree")
        severity = consensus.get("severity")

        # 一致 + 高置信 → 直接采信
        if agree is True and conf >= self.thresholds["bleach_accept"]:
            return ROUTE_ACCEPT, Decision(
                "bleaching", ROUTE_ACCEPT,
                f"双模型一致判「{bl.get('labelCn', bl['label'])}」（{conf:.0%}），直接采信",
                confidence=conf,
            )
        # 一致但置信略低 → 仍可采信，但标记
        if agree is True:
            return ROUTE_ACCEPT, Decision(
                "bleaching", ROUTE_ACCEPT,
                f"双模型一致但置信度 {conf:.0%} 偏低，采信但保留提示",
                confidence=conf,
            )
        # 无第二模型 + 高置信 → 采信
        if agree is None and conf >= self.thresholds["bleach_accept"]:
            return ROUTE_ACCEPT, Decision(
                "bleaching", ROUTE_ACCEPT,
                f"单模型高置信判「{bl.get('labelCn', bl['label'])}」（{conf:.0%}）",
                confidence=conf,
            )
        # 分歧（含强异议）→ 调 VLM
        alt_conf = _f(bl.get("altConfidence"))
        strong = severity == "review" or alt_conf >= self.thresholds["bleach_strong_conflict"]
        return ROUTE_VLM_REVIEW, Decision(
            "bleaching", ROUTE_VLM_REVIEW,
            (f"两模型强分歧：主「{bl.get('labelCn')}」{conf:.0%} vs "
             f"副「{bl.get('altLabelCn')}」{alt_conf:.0%}，交 VLM 二次判读"
             if strong else
             f"两模型分歧（主 {conf:.0%}），交 VLM 复核"),
            confidence=conf,
            detail={"severity": severity, "altConfidence": alt_conf},
        )

    def _judge_genus(self, cr: dict[str, Any]) -> tuple[str, Decision]:
        def _conf(item):
            # 弃权样本里置信度会被置为 None；NaN 也不能进 float/JSON
            if not item:
                return 0.0
            v = item.get("confidence")
            if v is None:
                return 0.0
            try:
                f = float(v)
                return f if f == f and abs(f) != float("inf") else 0.0
            except (TypeError, ValueError):
                return 0.0

        if not cr:
            return ROUTE_ACCEPT, Decision("genus", ROUTE_ACCEPT, "未做属识别，跳过")
        if cr.get("reliable") is False:
            top = cr.get("top") or []
            return ROUTE_HUMAN_REVIEW, Decision(
                "genus", ROUTE_HUMAN_REVIEW,
                cr.get("note", "属识别置信度不足，不给出属级结论"),
                confidence=_conf(top[0] if top else None),
            )
        top = cr.get("top") or []
        conf = _conf(top[0] if top else None)
        if conf >= self.thresholds["genus_accept"]:
            return ROUTE_ACCEPT, Decision(
                "genus", ROUTE_ACCEPT,
                f"属识别「{top[0].get('genus')}」{conf:.0%}，达到门槛",
                confidence=conf,
            )
        # BioCLIP 零样本置信低是常态，不阻断主结论，只标注
        return ROUTE_VLM_REVIEW, Decision(
            "genus", ROUTE_VLM_REVIEW,
            f"属识别置信 {conf:.0%} 偏低（零样本模型常见），仅作参考",
            confidence=conf,
        )


def backend_status() -> dict[str, Any]:
    """供 /health 暴露编排层状态。"""
    r = VLMReviewer()
    return {
        "orchestrator": "enabled",
        "vlmBackend": r.backend,
        "vlmModel": r.model if r.backend == "http" else None,
        "thresholds": THRESHOLDS,
    }
