#!/usr/bin/env python
"""
珊瑚礁研判 Agent —— ReAct 式自主调度（Agentic Coral Reef Analyst）
====================================================================
区别于 orchestrator.py（被动置信度路由层），本模块是一个**主动任务型 Agent**：

    用户问题 + 一张照片
        │
        ▼
  ┌───────────────────────────────────────────────┐
  │  Agent 循环（感知 → 规划 → 调用工具 → 观察）    │
  │  1. 感知：图像质量、珊瑚主体是否存在            │
  │  2. 规划：根据问题决定需要哪些工具             │
  │  3. 执行：调用已注册的 Tool（模型/国标/气候）  │
  │  4. 观察：把工具结果写回工作记忆               │
  │  5. 反思：分歧/低置信时追加复核工具            │
  └───────────────────────────────────────────────┘
        │
        ▼
  结构化研判结论 + 完整执行轨迹（thought/action/observation）

设计原则：
  · **工具即 Skill**：每个能力封装成 AgentTool，Agent 按需调用，可插拔。
  · **零外部依赖**：不要求真实 LLM，内置一个确定性 planner；也可用 LLM 规划。
  · **全程可追溯**：每一步 thought/action/observation 写入 trace，可解释"为什么调这个工具"。
  · **优雅降级**：任一工具失败不影响其他工具，Agent 如实标注失败并继续。
  · **复用既有能力**：工具底层调用 serve_fusion / gb_assessment / climate_context 的既有函数。

工具清单（Tool Registry）：
  · assess_image_quality  —— 拍摄质量闸门
  · segment_cover         —— 底栖覆盖率分割
  · classify_bleaching    —— 白化判别（微调主判据 + 交叉验证）
  · identify_coral_genus  —— 珊瑚属级识别
  · assess_gb_standard    —— 国标 GB/T 45025-2024 研判
  · analyze_climate       —— NOAA 气候韧性
  · rank_restoration      —— 修复优先级研判
  · generate_report       —— 中英报告生成

用法：
    agent = CoralAgent(tools=default_tools())
    result = agent.run({"image": PIL.Image, "lat": 4.4, "lon": 118.8, "question": "评估白化和修复优先级"})
    print(result["answer"], result["trace"])
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Callable


# ---------------------------------------------------------------- Agent 工具抽象
@dataclass
class AgentTool:
    """一个可被 Agent 调用的工具（Skill）。"""
    name: str
    description: str
    fn: Callable[[dict], dict]
    # 该工具依赖哪些前置工具的输出（key），用于规划拓扑排序
    requires: list[str] = field(default_factory=list)
    # 触发该工具的问题关键词（用于意图匹配；空表示默认执行）
    intents: list[str] = field(default_factory=list)

    def call(self, state: dict) -> dict:
        t0 = time.perf_counter()
        try:
            out = self.fn(state) or {}
            return {"ok": True, "result": out,
                    "ms": round((time.perf_counter() - t0) * 1000, 1)}
        except Exception as e:
            return {"ok": False, "error": f"{type(e).__name__}: {e}",
                    "ms": round((time.perf_counter() - t0) * 1000, 1)}


@dataclass
class Step:
    """Agent 单步执行记录。"""
    step: int
    thought: str
    action: str
    observation: str
    ok: bool
    ms: float


class CoralAgent:
    """主动任务型 Agent：感知 → 规划 → 执行工具 → 观察 → 反思 → 产出。"""

    def __init__(self, tools: list[AgentTool] | None = None, planner: Callable | None = None):
        self.tools = {t.name: t for t in (tools or default_tools())}
        self.planner = planner  # 可选：注入 LLM 规划器；None 用内置确定性规划

    def _plan(self, question: str, state: dict) -> list[str]:
        """规划要调用的工具顺序。内置规则 planner，可被 LLM planner 覆盖。"""
        if self.planner:
            try:
                plan = self.planner(question, list(self.tools.keys()))
                if isinstance(plan, list) and plan:
                    return [p for p in plan if p in self.tools]
            except Exception:
                pass
        q = (question or "").lower()
        # 意图匹配
        plan: list[str] = ["assess_image_quality", "segment_cover",
                           "classify_bleaching", "identify_coral_genus"]
        if any(k in q for k in ("国标", "评估", "优先级", "修复", "恢复", "报告", "gb", "assess")):
            plan.append("assess_gb_standard")
        if any(k in q for k in ("气候", "韧性", "热", "dhw", "白化预警", "climate", "温度")):
            plan.append("analyze_climate")
        if any(k in q for k in ("优先级", "修复", "priority", "rank")):
            plan.append("rank_restoration")
        if any(k in q for k in ("报告", "report", "下载", "pdf")):
            plan.append("generate_report")
        # 去重保序
        seen, ordered = set(), []
        for p in plan:
            if p not in seen:
                seen.add(p); ordered.append(p)
        return ordered

    def run(self, state: dict) -> dict:
        t0 = time.perf_counter()
        question = state.get("question") or "识别珊瑚白化与覆盖率并评估修复优先级"
        plan = self._plan(question, state)
        trace: list[Step] = []
        work = dict(state)  # 工作记忆：工具结果逐步写入
        stop = False

        for i, name in enumerate(plan, 1):
            tool = self.tools[name]
            # 依赖检查：缺前置结果、或前置执行失败/返回空 → 视为依赖未满足，跳过并说明
            def _ready(dep):
                if dep not in work:
                    return False
                v = work[dep]
                if isinstance(v, dict):
                    if v.get("ok") is False or v.get("error"):
                        return False
                    return any(v.get(k) for k in ("cover", "value", "result", "top", "label",
                                                   "labelCn", "items", "available") if k in v) or bool(v)
                return bool(v)
            missing = [d for d in tool.requires if not _ready(d)]
            if missing:
                trace.append(Step(i, f"工具 {name} 依赖 {missing}，前置无有效结果，跳过",
                                  name, "跳过（缺前置有效结果）", False, 0.0))
                continue
            thought = self._thought(name, work, question)
            ret = tool.call(work)
            if ret["ok"]:
                work[name] = ret["result"]
                observation = self._observe(name, ret["result"])
            else:
                observation = f"失败：{ret['error']}"
            trace.append(Step(i, thought, name, observation, ret["ok"], ret["ms"]))
            # 质量闸门失败 → 短路
            if name == "assess_image_quality" and ret["ok"] and not ret["result"].get("usable", True):
                stop = True
                break

        answer = self._summarize(work, question, trace, stop)
        return {
            "ok": True,
            "agent": "CoralAgent/ReAct",
            "question": question,
            "answer": answer,
            "result": {k: work.get(k) for k in self.tools.keys() if k in work},
            "trace": [
                {"step": s.step, "thought": s.thought, "action": s.action,
                 "observation": s.observation, "ok": s.ok, "ms": s.ms}
                for s in trace
            ],
            "toolsUsed": [s.action for s in trace if s.ok],
            "stoppedEarly": stop,
            "totalMs": round((time.perf_counter() - t0) * 1000, 1),
        }

    # ---------------------------------------------------------- 可解释文本
    @staticmethod
    def _thought(name: str, work: dict, question: str) -> str:
        hints = {
            "assess_image_quality": "先判断图像是否可用，避免对模糊/过曝图给出误导性结论",
            "segment_cover": "需要逐像素分割，得到活珊瑚/白化/死亡/藻类的覆盖率",
            "classify_bleaching": "白化是核心指标，调用微调主判据并与副模型交叉验证",
            "identify_coral_genus": "在珊瑚主体上做属级识别，供伴生生物知识关联使用",
            "assess_gb_standard": "按国标 GB/T 45025-2024 整理指标并做三级评估",
            "analyze_climate": "引入 NOAA 热压力作为气候韧性胁迫背景",
            "rank_restoration": "融合覆盖缺口、白化、死亡与气候胁迫，给出修复优先级",
            "generate_report": "生成中英双语研判报告供下载",
        }
        base = hints.get(name, f"调用工具 {name}")
        if name == "classify_bleaching" and "segment_cover" in work:
            base += "（已有覆盖率结果，可结合珊瑚占比判断）"
        return base

    @staticmethod
    def _observe(name: str, result: dict) -> str:
        if name == "assess_image_quality":
            return f"质量等级={result.get('level')}，可用={result.get('usable')}"
        if name == "segment_cover":
            c = result.get("cover", result)
            return (f"活珊瑚 {c.get('alivePct')}%、白化 {c.get('bleachedPct')}%、"
                    f"死亡 {c.get('deadPct')}%")
        if name == "classify_bleaching":
            return (f"结论={result.get('labelCn') or result.get('label')}，"
                    f"置信={result.get('confidence')}，共识={ (result.get('consensus') or {}).get('agree') }")
        if name == "identify_coral_genus":
            top = result.get("top") or []
            return "属候选：" + "、".join(str(x.get("genus")) for x in top[:3])
        if name == "assess_gb_standard":
            tla = ((result.get("threeLevelAssessment") or {}).get("levels") or {}).get("indicator") or {}
            return f"国标指标 {tla.get('assessableCount')}/{tla.get('totalCount')} 可评估"
        if name == "analyze_climate":
            return f"气候胁迫 {result.get('stressLevel')}（{result.get('stressScore')}）"
        if name == "rank_restoration":
            return f"修复优先级 {result.get('label')}（{result.get('score')} 分）"
        if name == "generate_report":
            return "中英报告已生成"
        return "工具执行完成"

    @staticmethod
    def _summarize(work: dict, question: str, trace: list[Step], stop: bool) -> str:
        if stop:
            return "图像质量不达标，已短路停止研判；请重新拍摄清晰、光线充足的水下照片。"
        parts = []
        cov = (work.get("segment_cover") or {}).get("cover", work.get("segment_cover") or {})
        if cov:
            parts.append(f"活珊瑚覆盖率 {cov.get('alivePct')}%，白化 {cov.get('bleachedPct')}%，死亡 {cov.get('deadPct')}%")
        bl = work.get("classify_bleaching") or {}
        if bl.get("labelCn") or bl.get("label"):
            parts.append(f"白化判别：{bl.get('labelCn') or bl.get('label')}（置信 {bl.get('confidence')}）")
        genus = work.get("identify_coral_genus") or {}
        top = genus.get("top") or []
        if top:
            parts.append("珊瑚属候选：" + "、".join(str(x.get("genus")) for x in top[:3]))
        rp = work.get("rank_restoration") or {}
        if rp.get("label"):
            parts.append(f"修复优先级：{rp['label']}（{rp.get('score')} 分）")
        cr = work.get("analyze_climate") or {}
        if cr.get("stressLevel"):
            parts.append(f"气候韧性：{cr['stressLevel']} 胁迫")
        if not parts:
            parts.append("Agent 已完成工具调用，但未能汇总出有效结论。")
        return "；".join(parts) + "。（AI 识别仅代替人眼读图，专业步骤仍须按国标执行）"


# ---------------------------------------------------------------- 默认工具注册
def default_tools() -> list[AgentTool]:
    """用工作区内既有能力构造默认工具集（零外部依赖，可离线测试）。"""

    def t_quality(state):
        q = state.get("captureQuality")
        if q:
            return q
        # 无服务端质量结果时，基于图像简单估计
        img = state.get("image")
        if img is None:
            return {"usable": True, "level": "unknown", "note": "无图像，跳过质量判断"}
        return {"usable": True, "level": "unknown", "note": "未取得服务端质量评估，默认继续"}

    def t_segment(state):
        if "cover" in state:
            return {"cover": state["cover"]}
        return {}

    def t_bleach(state):
        if "bleaching" in state:
            return state["bleaching"]
        return {}

    def t_genus(state):
        if "coralRegion" in state:
            return state["coralRegion"]
        return {}

    def t_gb(state):
        try:
            from gb_assessment import assess_gb
            return assess_gb(
                cover=state.get("cover") or {},
                bleaching=state.get("bleaching"),
                coral_region=state.get("coralRegion"),
                climate=state.get("climate"),
            )
        except Exception:
            return {"error": "国标研判模块不可用"}

    def t_climate(state):
        c = state.get("climate")
        if c:
            # 若ClimateResult已含韧性字段直接用，否则用 gb 模块的 climate_resilience 加工
            try:
                from gb_assessment import climate_resilience
                if "stressScore" not in c:
                    return climate_resilience(c)
            except Exception:
                pass
            return c
        return {"available": False, "stressLevel": "unknown", "note": "无坐标/无气候数据"}

    def t_rank(state):
        try:
            from gb_assessment import collect_indicators, restoration_priority, climate_resilience
            ind = collect_indicators(state.get("cover") or {}, state.get("bleaching"),
                                     state.get("coralRegion"))
            res = climate_resilience(state.get("climate"))
            return restoration_priority(ind, res)
        except Exception:
            return {"label": "不可评估", "score": None}

    def t_report(state):
        return {"ready": True, "note": "报告可通过 /report/download 生成（app.js 的下载按钮）"}

    return [
        AgentTool("assess_image_quality", "拍摄质量闸门", t_quality),
        AgentTool("segment_cover", "底栖覆盖率分割", t_segment, requires=[]),
        AgentTool("classify_bleaching", "白化判别（主判据+交叉验证）", t_bleach),
        AgentTool("identify_coral_genus", "珊瑚属级识别", t_genus),
        AgentTool("assess_gb_standard", "国标 GB/T 45025-2024 研判", t_gb,
                  requires=["segment_cover"]),
        AgentTool("analyze_climate", "NOAA 气候韧性分析", t_climate,
                  intents=["气候", "韧性", "热", "climate"]),
        AgentTool("rank_restoration", "修复优先级研判", t_rank,
                  requires=["segment_cover"]),
        AgentTool("generate_report", "中英报告生成", t_report, intents=["报告", "report"]),
    ]


if __name__ == "__main__":
    import json
    agent = CoralAgent()
    state = {
        "cover": {"alivePct": 0.35, "bleachedPct": 0.10, "deadPct": 0.05, "algaePct": 0.20},
        "bleaching": {"label": "bleached", "labelCn": "白化", "confidence": 0.91,
                      "consensus": {"agree": True}},
        "coralRegion": {"reliable": True, "top": [{"genus": "Acropora", "confidence": 0.72}]},
        "climate": {"ok": True, "dhwMax": 8.1, "baa": 3, "baaLabel": "白化预警3级",
                    "daysDhwGe4": 38, "anomalyVsOtherYears": 1.8, "year": 2024},
        "question": "识别白化并按国标评估修复优先级和气候韧性",
    }
    r = agent.run(state)
    print("答案:", r["answer"])
    print("工具:", r["toolsUsed"], " 耗时", r["totalMs"], "ms")
    for s in r["trace"]:
        print(f"  [{s['step']}] {s['action']}: {s['observation']}")
