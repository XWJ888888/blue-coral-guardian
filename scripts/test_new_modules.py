#!/usr/bin/env python
"""新增模块契约测试（国标 / 报告 / 训练数据类），不依赖 torch。"""
import sys
import json
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

PASS = 0
FAIL = 0


def check(name, cond):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS  {name}")
    else:
        FAIL += 1
        print(f"  FAIL  {name}")


def main():
    print("=== 国标模块 gb_assessment ===")
    from gb_assessment import (
        collect_indicators, three_level_assessment, grade_effect,
        climate_resilience, associate_benthos, assess_gb, indicators_bilingual,
        restoration_priority, workflow,
    )

    cover = {"alivePct": 0.35, "bleachedPct": 0.10, "deadPct": 0.05,
             "algaePct": 0.20, "coralTotalPct": 0.50}
    ind = collect_indicators(cover, {"label": "bleached"})
    check("覆盖率 0-1 转 0-100", ind["observations"]["coralCover"]["value"] == 35.0)
    check("白化率 = 白化/珊瑚总量", ind["observations"]["bleachingRate"]["value"] == 20.0)
    check("死亡率 = 死亡/珊瑚总量", ind["observations"]["mortalityRate"]["value"] == 10.0)
    check("藻类覆盖率", ind["observations"]["macroalgaeCover"]["value"] == 20.0)
    check("病害标为需现场调查", ind["observations"]["diseaseRate"]["source"] == "requires_field_survey")
    check("鱼类标为超范围", ind["observations"]["fishDensity"]["source"] == "out_of_scope")
    check("标签规范化 non_healthy", ind["observations"]["bleachingRate"]["labelCanonical"] == "non_healthy")

    # 三级评估（新契约：逐指标 items + overallRecoveryRate）
    ta = three_level_assessment(ind, target={"coralCover": 60}, baseline={"coralCover": 20})
    items = ta["levels"]["indicator"]["items"]
    cover_item = next((x for x in items if x["key"] == "coralCover"), {})
    # 恢复率 = (35-20)/(60-20) = 0.375 → 部分恢复
    check("恢复率计算正确", abs(cover_item.get("recoveryRate", -1) - 0.375) < 1e-6)
    check("三级结构完整", set(ta["levels"].keys()) == {"indicator", "station", "restoration_area"})
    check("站位级标注单图不可评估", ta["levels"]["station"]["available"] is False)
    check("逐指标评估覆盖全部指标", len(items) == 8)
    check("越低越好指标方向归一", next(x for x in items if x["key"] == "bleachingRate")["direction"] == "down")
    check("缺基线时不可评估", grade_effect(None)["key"] == "na")
    check("高恢复率判良好", grade_effect(0.9)["key"] == "good")
    check("低恢复率判差", grade_effect(0.1)["key"] == "poor")

    # 气候韧性（新契约：stressScore/stressLevel + 多维胁迫）
    cr = climate_resilience({"ok": True, "dhwMax": 9.2, "baa": 2, "baaLabel": "警戒",
                             "daysDhwGe4": 45, "anomalyVsOtherYears": 2.0})
    check("高DHW判高/严重胁迫", cr["stressLevel"] in ("high", "severe"))
    check("气候胁迫评分在0-100", 0 <= cr["stressScore"] <= 100)
    check("恢复潜力有值", cr["recoveryPotential"] not in (None, ""))
    check("无气候数据优雅降级", climate_resilience(None)["available"] is False)

    # 修复优先级（新功能）
    rp = restoration_priority(ind, cr)
    check("修复优先级有等级", rp["level"] in ("high", "medium", "low", "minimal"))
    check("修复优先级有理由", len(rp["reasons"]) >= 1)
    check("修复优先级打分0-100", 0 <= rp["score"] <= 100)

    # 国标 6 步流程（新功能）
    wf = workflow()
    check("国标流程6步", len(wf["steps"]) == 6)
    check("流程标注AI/人工职责", all("owner" in s for s in wf["steps"]))

    # 伴生生物知识关联
    ba = associate_benthos({"reliable": True, "top": [{"genus": "Acropora", "confidence": 0.8}]})
    check("Acropora 关联高蛋白礁鱼", any("高蛋白" in s for s in ba["items"][0]["associated"]))
    check("声明为知识关联非识别", "knowledge" in ba["type"])
    check("弃权属不产出关联", associate_benthos({"reliable": False, "top": [{"genus": "Acropora"}]})["items"] == [])

    g = assess_gb(cover, {"label": "bleached"},
                  {"reliable": True, "top": [{"genus": "Acropora"}]},
                  target={"coralCover": 60}, baseline={"coralCover": 20})
    check("总入口返回国标号", g["standard"] == "GB/T 45025-2024")
    check("角色声明强调不替代专业", "不替代" in g["roleStatement"] or "仍须" in g["roleStatement"])
    check("中英指标表 >=8 项", len(indicators_bilingual()) >= 8)

    print("=== 报告模块 report_export ===")
    from report_export import build_html, build_pdf, export_report

    h = build_html("珊瑚礁评估报告", "zh", [("章节", "正文内容")],
                   {"sub": "测试", "kvs": [("优先级", 68)]})
    check("HTML 含标题", "珊瑚礁评估报告" in h)
    check("HTML 含 viewport(手机适配)", "viewport" in h)
    check("HTML 自包含内联样式", "<style>" in h)
    h_en = build_html("Coral Report", "en", [("Section", "Body")])
    check("英文 lang 正确", 'lang="en"' in h_en or "lang='en'" in h_en)

    with tempfile.TemporaryDirectory() as td:
        r = {"report": "中文报告正文：覆盖率35%，白化率20%。",
             "reportEn": "EN report: cover 35%, bleaching 20%.",
             "priority": 68, "gradeLabel": "中优先"}
        paths = export_report(r, td, "测试礁区")
        check("生成中文HTML", paths["html_zh"] and Path(paths["html_zh"]).exists())
        check("生成英文HTML", paths["html_en"] and Path(paths["html_en"]).exists())
        zh_text = Path(paths["html_zh"]).read_text(encoding="utf-8")
        check("中文报告内容写入", "覆盖率35%" in zh_text)
        # PDF 可能不可用（缺 reportlab），允许 None，但不能报错
        check("PDF 字段存在", "pdf_zh" in paths and "pdf_en" in paths)

    print(f"\n结果: {PASS} PASS / {FAIL} FAIL")
    if FAIL:
        sys.exit(1)


if __name__ == "__main__":
    main()
