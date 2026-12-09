#!/usr/bin/env python
"""CoralAgent（ReAct 式调度）契约测试：零外部依赖。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

PASS = FAIL = 0


def check(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1; print(f"  PASS  {name}")
    else:
        FAIL += 1; print(f"  FAIL  {name}  {detail}")


def main():
    from coral_agent import CoralAgent, AgentTool, default_tools

    print("=== 工具注册表 ===")
    tools = default_tools()
    names = [t.name for t in tools]
    check("默认8个工具", len(tools) == 8, str(names))
    for must in ("assess_image_quality", "segment_cover", "classify_bleaching",
                 "identify_coral_genus", "assess_gb_standard", "analyze_climate",
                 "rank_restoration", "generate_report"):
        check(f"含工具 {must}", must in names)
    check("国标工具依赖分割", "segment_cover" in next(t for t in tools if t.name == "assess_gb_standard").requires)

    print("=== 规划（planner） ===")
    agent = CoralAgent(tools=tools)
    plan_basic = agent._plan("识别白化和覆盖率", {})
    check("基础问题规划核心工具", "classify_bleaching" in plan_basic and "segment_cover" in plan_basic)
    plan_full = agent._plan("按国标评估修复优先级和气候韧性并生成报告", {})
    for must in ("assess_gb_standard", "analyze_climate", "rank_restoration", "generate_report"):
        check(f"完整问题规划 {must}", must in plan_full)
    check("规划去重保序", len(plan_full) == len(set(plan_full)))

    print("=== ReAct 执行 ===")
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
    check("返回 agent 标识", r["agent"] == "CoralAgent/ReAct")
    check("有自然语言答案", bool(r["answer"]))
    check("答案含白化结论", "白化" in r["answer"])
    check("答案含属种", "Acropora" in r["answer"])
    check("答案含优先级", "优先级" in r["answer"])
    check("执行轨迹非空", len(r["trace"]) >= 4)
    check("轨迹含 thought/action/observation",
          all({"thought", "action", "observation"} <= set(s) for s in r["trace"]))
    check("工具按规划调用", "classify_bleaching" in r["toolsUsed"])
    check("国标工具已调用", "assess_gb_standard" in r["toolsUsed"])
    check("气候工具已调用", "analyze_climate" in r["toolsUsed"])
    check("总耗时记录", r["totalMs"] >= 0)

    print("=== 优雅降级 ===")
    # 问题含"国标"会规划国标工具，但不给 cover → segment_cover 返回空 → 国标因缺有效前置被跳过
    r2 = agent.run({"question": "按国标评估", "bleaching": {"label": "healthy", "labelCn": "健康"}})
    check("缺数据仍返回结果", r2["ok"] is True)
    check("国标工具缺依赖被跳过", any("跳过" in s["observation"] for s in r2["trace"]))

    print("=== 质量闸门短路 ===")
    r3 = agent.run({"question": "识别白化", "captureQuality": {"usable": False, "level": "poor"}})
    check("质量不合格短路", r3["stoppedEarly"] is True)
    check("短路后答案提示重拍", "重拍" in r3["answer"] or "质量" in r3["answer"])

    print("=== 自定义 planner 注入 ===")
    def my_planner(q, avail): return ["classify_bleaching"]
    a2 = CoralAgent(tools=tools, planner=my_planner)
    r4 = a2.run(state)
    check("自定义 planner 生效", r4["toolsUsed"] == ["classify_bleaching"])

    print(f"\n结果: {PASS} PASS / {FAIL} FAIL")
    sys.exit(1 if FAIL else 0)


if __name__ == "__main__":
    main()
