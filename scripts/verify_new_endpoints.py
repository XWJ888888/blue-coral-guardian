#!/usr/bin/env python
"""端到端验证新增端点（需服务运行）。检验国标研判/指标表/报告下载。"""
import json
import sys
import urllib.request
import urllib.error

BASE = "http://127.0.0.1:8000"
PASS = FAIL = 0


def check(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  PASS  {name}")
    else:
        FAIL += 1
        print(f"  FAIL  {name}  {detail}")


def post(path, body):
    data = json.dumps(body).encode("utf-8")
    req = urllib.request.Request(BASE + path, data=data,
                                 headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=90) as r:
        return r.status, json.loads(r.read().decode("utf-8"))


def get(path):
    with urllib.request.urlopen(BASE + path, timeout=30) as r:
        return r.status, json.loads(r.read().decode("utf-8"))


def main():
    print("=== 服务健康检查 ===")
    try:
        st, h = get("/health")
        check("服务在线", st == 200, str(h)[:100])
        print(f"  modelBackend={h.get('modelBackend')} device={h.get('device')}")
        print(f"  segmentation={h.get('segmentation')} species={h.get('species')}")
    except Exception as e:
        print(f"  服务不可达: {e}")
        print("  请先运行 启动.bat 或 serve_fusion.py")
        sys.exit(2)

    print("=== 国标指标表 /assess/indicators ===")
    try:
        st, j = get("/assess/indicators")
        check("指标端点 200", st == 200)
        check("国标号正确", j.get("standard") == "GB/T 45025-2024")
        check("指标 >=8", len(j.get("indicators", [])) >= 8)
        ai_keys = [i["key"] for i in j.get("indicators", []) if i.get("readable_by_ai") == "yes"]
        check("AI可读指标含覆盖率/白化率", "coralCover" in ai_keys and "bleachingRate" in ai_keys)
    except Exception as e:
        check("指标端点可访问", False, str(e))

    print("=== 国标研判 /assess/gb ===")
    payload = {
        "cover": {"alivePct": 0.35, "bleachedPct": 0.10, "deadPct": 0.05,
                  "algaePct": 0.20, "coralTotalPct": 0.50},
        "bleaching": {"label": "bleached", "labelCn": "白化"},
        "coralRegion": {"reliable": True, "top": [{"genus": "Acropora", "confidence": 0.8}]},
        "target": {"coralCover": 60}, "baseline": {"coralCover": 20},
    }
    try:
        st, j = post("/assess/gb", payload)
        check("研判端点 200", st == 200)
        check("国标号正确", j.get("standard") == "GB/T 45025-2024")
        check("三级评估存在", "threeLevelAssessment" in j)
        check("伴生生物知识关联", len(j.get("benthosAssociation", {}).get("items", [])) > 0)
        check("气候韧性维度", "climateResilience" in j)
        ind = j.get("threeLevelAssessment", {}).get("levels", {}).get("indicator", {})
        items = ind.get("items", [])
        check("逐指标评估已生成", len(items) >= 8, f"items={len(items)}")
        cover_item = next((x for x in items if x["key"] == "coralCover"), {})
        rr = cover_item.get("recoveryRate")
        check("恢复率可计算", rr is not None, f"rr={rr}")
        check("国标6步流程存在", len((j.get("workflow") or {}).get("steps", [])) == 6)
        check("修复优先级存在", j.get("restorationPriority", {}).get("score") is not None)
    except Exception as e:
        check("研判端点可访问", False, str(e))

    print("=== 报告下载 /report/download ===")
    pr = {
        "report": "珊瑚礁生态评估报告：活珊瑚覆盖率35%，白化率20%，建议人工复核。",
        "reportEn": "Coral reef assessment: coral cover 35%, bleaching 20%.",
        "priority": 68, "gradeLabel": "中优先", "bleachRatioOfCoral": 0.2,
    }
    try:
        st, j = post("/report/download", {"siteName": "验证礁区", "priorityResult": pr})
        check("报告端点 200", st == 200)
        check("生成成功", j.get("ok") is True)
        f = j.get("files", {})
        check("中文HTML链接", bool(f.get("html_zh")), str(f.get("html_zh")))
        check("英文HTML链接", bool(f.get("html_en")), str(f.get("html_en")))
        # 验证HTML真能通过静态路径访问
        if f.get("html_zh") and f["html_zh"].get("url"):
            from urllib.parse import quote
            url = BASE + quote(f["html_zh"]["url"], safe="/:?=&")
            try:
                with urllib.request.urlopen(url, timeout=20) as r:
                    body = r.read().decode("utf-8", "ignore")
                    check("HTML可下载访问", "珊瑚礁" in body, body[:80])
            except Exception as e:
                check("HTML可下载访问", False, str(e))
        print(f"  PDF可用: {j.get('pdfAvailable')}")
    except Exception as e:
        check("报告端点可访问", False, str(e))

    print("=== Agent 自主调度 /agent/tools ===")
    try:
        st, j = get("/agent/tools")
        check("Agent工具端点 200", st == 200)
        check("Agent标识正确", "CoralAgent" in j.get("agent", ""))
        names = [t["name"] for t in j.get("tools", [])]
        check("Agent工具 >=8", len(names) >= 8, str(names))
        check("含国标研判工具", "assess_gb_standard" in names)
        check("含气候韧性工具", "analyze_climate" in names)
    except Exception as e:
        check("Agent工具端点可访问", False, str(e))

    print(f"\n结果: {PASS} PASS / {FAIL} FAIL")
    sys.exit(1 if FAIL else 0)


if __name__ == "__main__":
    main()
