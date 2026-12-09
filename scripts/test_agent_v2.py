#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
test_agent_v2.py —— Agent 服务层自测（不依赖 GPU / 不依赖 HTTP）
================================================================
覆盖 11 条需求里可离线验证的部分：
  ① 感知预处理（图像质量、传感器清洗/异常点/完整度、视频抽帧接口）
  ② 规划器（无坐标/无图像时跳过原因、依赖裁剪）+ 记忆池（写入/召回/上下文）
  ③ 工具注册表（未注册工具、异常重试、可选工具失败不致命）
  ④ 知识检索（国标条目命中 + 引用字段）
  ⑦ 优先级（四因子、缺因子归一、无点位降级）
  ⑧ 告警阈值（DHW 越界触发、可闭环）
  ⑩ 反思（完整性/逻辑/基线检查）
  ⑪ 接口契约（router 路由存在、appPayload 与原有字段同名）

运行：python scripts/test_agent_v2.py
"""
from __future__ import annotations

import io
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from PIL import Image

import agent.memory as M
from agent import perception, planner, reflection
from agent.knowledge import kb
from agent.runtime import AgentRuntime
from agent.tools import ToolRegistry, ToolSpec, build_tools

PASS, FAIL = 0, 0


def ok(cond, msg):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  ✓ {msg}")
    else:
        FAIL += 1
        print(f"  ✗ {msg}")


def test_perception():
    print("\n[① 感知接入]")
    img = Image.new("RGB", (640, 480), (60, 110, 120))
    buf = io.BytesIO(); img.save(buf, "PNG")
    obs = perception.ingest_image(buf.getvalue(), {"lat": 16.8, "lon": 112.3})
    ok(obs["image"].size[0] <= 1600, "图像标准化（长边限幅）")
    ok(obs["quality"]["level"] in ("good", "warn", "poor"), "拍摄质量三档判定")
    ok(obs["lat"] == 16.8 and obs["lon"] == 112.3, "经纬度绑定")

    s = perception.ingest_sensor({"readings": [
        {"ts": "2026-06-01 08:00", "sst": 30.1, "salinity": 34.1, "ph": 8.1},
        {"ts": "2026-06-01 09:00", "sst": 30.3, "salinity": 34.0, "ph": 8.08},
        {"ts": "2026-06-01 09:00", "sst": 30.4},                     # 重复时间戳
        {"ts": "2026-06-01 10:00", "sst": 99.0, "ph": 8.05},         # 越界值
        {"ts": "2026-06-01 11:00", "sst": 30.6, "ph": 8.0},
        {"ts": "2026-06-01 12:00", "sst": 30.9, "ph": 7.98},
        {"ts": "2026-06-01 13:00", "sst": 55.0, "ph": 7.95},         # 异常点
    ]})
    ok(len(s["series"]) == 6, "时间戳去重（7 条 → 6 条）")
    ok(any("超出物理范围" in i for i in s["issues"]), "越界值置缺测并记录")
    ok("sst" in s["features"] and s["features"]["sst"]["max"] <= 55, "时序特征提取")
    ok(s["coverage"] and s["coverage"]["completeness"] > 0.9, "采样间隔推断完整度")


def test_planner():
    print("\n[② 规划器]")
    p1 = planner.plan({"kind": "image", "imageBytes": b"x", "lat": 16.8, "lon": 112.3})
    tools1 = [s["tool"] for s in p1["steps"]]
    ok("point_bind" in tools1 and "thermal_stress" in tools1, "有图有坐标：全链路")
    p2 = planner.plan({"kind": "image", "imageBytes": b"x"})
    ok(any(s["step"] == "s5" for s in p2["skipped"]), "无坐标：点位链路明确跳过并说明原因")
    ok("point_bind" not in [s["tool"] for s in p2["steps"]], "无坐标：不排点位子任务")
    p3 = planner.plan({"kind": "sensor", "sensor": {"readings": []}, "lat": 1, "lon": 2})
    ok("segment_cover" not in [s["tool"] for s in p3["steps"]], "传感器通道不排图像推理")
    order = planner.topological(p3["steps"])
    pos = {s["id"]: i for i, s in enumerate(order)}
    ok(all(pos[d] < pos[s["id"]] for s in order for d in s["deps"]), "拓扑排序满足依赖")


def test_memory():
    print("\n[② 记忆池]")
    M.init()
    pid = "pt_test_mem"
    M.upsert_point({"id": pid, "name": "测试点位", "lat": 16.8, "lon": 112.3})
    ok(M.get_point(pid)["name"] == "测试点位", "点位写入/读取")
    M.remember("analysis", "a1", "西沙永兴岛活珊瑚覆盖低，白化严重，建议优先投放", pid)
    M.remember("analysis", "a2", "同点位去年 DHW 8.2，出现大面积白化", pid)
    hits = M.recall("白化 覆盖 优先级", point_id=pid, k=3)
    ok(len(hits) >= 1 and hits[0]["score"] > 0, "向量记忆召回（余弦相似）")
    M.save_analysis({"id": "ana_test", "point_id": pid, "verdict": "中", "score": 55,
                     "result": {"cover": {"alivePct": 0.2}, "bleaching": {"label": "bleached"}},
                     "trace": [], "summary": "测试"})
    ctx = M.point_context(pid)
    ok(ctx["count"] >= 1 and ctx["baselineScore"] == 55, "同点位上下文与基线均分")
    M.save_task({"id": "task_test", "point_id": pid, "kind": "image", "status": "running",
                 "plan": [{"id": "s1", "tool": "quality_gate"}], "state": {"done": ["s1"]}})
    t = M.get_task("task_test")
    ok(t["plan"][0]["id"] == "s1", "任务检查点可落库（断点续跑基础）")


def test_tools():
    print("\n[③ 工具注册表]")
    reg = ToolRegistry(build_tools())
    ok("bleach_classify" in reg.names() and len(reg.names()) >= 12, "注册表含全部工具")
    r = reg.call("not_exist", {})
    ok(r["ok"] is False and "未注册" in r["error"], "未注册工具直接报错")

    calls = {"n": 0}

    def flaky(ctx):
        calls["n"] += 1
        if calls["n"] == 1:
            raise TimeoutError("timeout")
        return {"value": 1}

    reg2 = ToolRegistry([ToolSpec("flaky", "重试测试", flaky, retries=1)])
    r2 = reg2.call("flaky", {})
    ok(r2["ok"] and r2["attempts"] == 2, "可重试异常自动重试")

    def boom(ctx):
        raise ValueError("不可恢复")

    reg3 = ToolRegistry([ToolSpec("boom", "异常测试", boom, retries=2)])
    r3 = reg3.call("boom", {})
    ok(r3["ok"] is False and r3["attempts"] == 1, "不可重试异常不重试，直接分流")


def test_kb():
    print("\n[④ 知识检索]")
    k = kb()
    hits = k.search("白化 分级 国标 判定", k=3)
    ok(len(hits) > 0 and all("doc" in h and "text" in h for h in hits), "国标条目命中且可溯源")
    c = k.citation("DHW 阈值 白化预警", k=2)
    ok(all(set(x) >= {"doc", "section", "quote"} for x in c), "引用含文档/章节/原文摘录")


def test_priority_and_alerts():
    print("\n[⑦⑧ 优先级与告警]")
    rt = AgentRuntime(deps={})
    ctx = {
        "segment_cover": {"cover": {"alivePct": 0.1, "bleachedPct": 0.15, "deadPct": 0.02,
                                    "coralTotalPct": 0.27, "bleachingShareOfCoral": 0.55}},
        "bleach_classify": {"label": "bleached", "labelCn": "白化", "confidence": 0.93},
        "point_bind": {"bound": True, "level": "bound", "site": {"nameCn": "西沙·永兴岛",
                                                                 "subRegion": "西沙群岛",
                                                                 "region": "南海"}},
        "thermal_stress": {"available": True, "forecast": {"dhwMax": 9.4, "daysDhw4": 42,
                                                           "daysDhw8": 12, "baaMax": 4,
                                                           "level": "4级：严重白化+死亡风险",
                                                           "history": {"bleachingFrequency": 0.6,
                                                                       "series": [{"year": 2024}]}},
                           "resilience": {"stressScore": 82, "stressLevel": "high"}},
        "species_identify": {"top1": {"genus": "Acropora"}, "genusTop": [{"genus": "Acropora"}],
                             "level": "species", "top5": [{"genus": "Acropora"}]},
        "analysisId": "ana_test", "pointId": "pt_test_mem",
    }
    from agent.tools import t_alert_dispatch, t_priority_rank, t_review_ticket
    pr = t_priority_rank(ctx)
    ok(pr["available"] and 0 <= pr["score"] <= 100, "优先级评分在 0-100")
    ok(set(pr["factors"]) == {"bleaching", "vulnerability", "germplasm", "accessibility"},
       "四因子齐备（白化/脆弱性/种质/可达性）")
    ok(bool(pr["managementPlan"]["actions"]), "输出差异化管护方案")
    al = t_alert_dispatch(ctx)
    ok(al["triggered"] >= 2, "DHW 与白化占比双越界触发告警")
    rv = t_review_ticket(ctx)
    ok(rv["needed"] is False, "证据充分时不滥开工单（高风险≠需复核）")
    low = dict(ctx)
    low["bleach_classify"] = {"label": "bleached", "labelCn": "白化", "confidence": 0.41}
    low["species_identify"] = {"level": "genus", "note": "证据不足以下种"}
    low["quality_gate"] = {"usable": False}
    ok(t_review_ticket(low)["needed"] is True, "低置信/证据不足时生成复核工单")

    ctx2 = dict(ctx)
    ctx2["thermal_stress"] = {"available": False, "reason": "无点位数据"}
    ctx2["point_bind"] = {"bound": False, "level": "unbound", "note": "超出参考半径"}
    pr2 = t_priority_rank(ctx2)
    ok(pr2["coverageNote"], "无点位时标注降级说明")


def test_reflection():
    print("\n[⑩ 反思]")
    base = {"quality_gate": {"usable": True}, "segment_cover": {"cover": {"alivePct": 0.3,
            "coralTotalPct": 0.3, "bleachingShareOfCoral": 0.0}},
            "bleach_classify": {"label": "bleached", "confidence": 0.9},
            "point_bind": {"bound": True}, "priority_rank": {"available": True, "score": 50,
                                                            "label": "中", "factors": {}}}
    a = reflection.audit(base)
    ok(any(i["code"] == "LOGIC_BLEACH_VS_COVER" for i in a["issues"]), "识别到逻辑矛盾（判白化但占比 0）")
    ok("verdict" in a and 0 <= a["confidence"] <= 1, "输出结论等级与置信度")
    bad = dict(base); bad["quality_gate"] = {"usable": False}
    b = reflection.audit(bad)
    ok(b["passed"] is False, "质量不达标时判定为未通过")
    ok(any(x["type"] == "review" for x in b["actions"]), "未通过时给出复核动作")


def test_runtime_sensor_flow():
    print("\n[全链路：传感器通道]")
    rt = AgentRuntime(deps={})
    out = rt.run({"kind": "sensor", "lat": 16.834, "lon": 112.338,
                  "question": "评估气候韧性与投放优先级",
                  "sensor": {"readings": [
                      {"ts": "2026-06-01 08:00", "sst": 30.2, "dhw": 4.6, "ph": 8.1},
                      {"ts": "2026-06-02 08:00", "sst": 30.8, "dhw": 5.2, "ph": 8.05},
                      {"ts": "2026-06-03 08:00", "sst": 31.1, "dhw": 5.8, "ph": 8.0}]}})
    ok(out["ok"] and len(out["trace"]) >= 5, "传感器通道跑通并留下轨迹")
    ok(out["result"]["priority"]["score"] is not None, "给出优先级分数")
    ok("appPayload" in out and "cover" in out["appPayload"], "返回兼容原接口的 appPayload")
    ok(out["reflection"]["verdict"], "带反思结论")


def test_api_contract():
    print("\n[⑪ 接口契约]")
    from agent.api import build_router
    r = build_router({})
    paths = {x.path for x in r.routes}
    need = {"/agent/v2/analyze", "/agent/v2/analyze/app", "/agent/v2/ingest/image",
            "/agent/v2/ingest/video", "/agent/v2/ingest/sensor", "/agent/v2/sites",
            "/agent/v2/alerts", "/agent/v2/reviews", "/agent/v2/report/{lang}/{fmt}",
            "/agent/v2/capabilities", "/agent/v2/kb/search", "/agent/v2/memory/search"}
    missing = need - paths
    ok(not missing, f"路由齐备（缺: {missing or '无'}）")


if __name__ == "__main__":
    test_perception(); test_planner(); test_memory(); test_tools(); test_kb()
    test_priority_and_alerts(); test_reflection(); test_runtime_sensor_flow(); test_api_contract()
    print(f"\n{'='*54}\n通过 {PASS} / {PASS+FAIL}" + (f"，失败 {FAIL}" if FAIL else "，全部通过"))
    sys.exit(0 if FAIL == 0 else 1)
