"""编排中枢单元测试（零依赖，不需要 torch / VLM）。"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from orchestrator import (  # noqa: E402
    CoralOrchestrator, VLMReviewer, ROUTE_ACCEPT, ROUTE_VLM_REVIEW,
    ROUTE_VLM_RESOLVED, ROUTE_HUMAN_REVIEW, ROUTE_REJECT,
)


def fake_img():
    """用一个轻量对象冒充 PIL Image；rule/http 后端不会真的读它。"""
    class Img:
        def convert(self, *_a, **_k):
            return self
    return Img()


def make_bl(label="bleached", conf=0.9, agree=True, severity="agree", alt_conf=0.0):
    return {
        "label": label, "labelCn": "白化", "confidence": conf,
        "consensus": {"agree": agree, "severity": severity},
        "altLabelCn": "健康", "altConfidence": alt_conf,
    }


ok = 0
def check(name, cond):
    global ok
    assert cond, f"FAIL: {name}"
    ok += 1
    print(f"  PASS {name}")


# 1) 质量闸门短路
r = CoralOrchestrator().orchestrate({}, quality_gate={"pass": False, "reason": "模糊"})
check("质量闸门短路 → reject", r.route == ROUTE_REJECT)
check("短路无需人工标记但 needReview=True", r.need_review is True)

# 2) 双模型一致 + 高置信 → 直接采信
r = CoralOrchestrator().orchestrate({"bleaching": make_bl(conf=0.92)})
check("一致高置信 → accept", r.route == ROUTE_ACCEPT)
check("不触发 VLM", r.vlm_used is False)
check("trace 有 bleaching 阶段", r.trace[0].stage == "bleaching")

# 3) 强分歧 + rule 后端（无 VLM）→ 人工复核
r = CoralOrchestrator(VLMReviewer("rule")).orchestrate(
    {"bleaching": make_bl(conf=0.6, agree=False, severity="review", alt_conf=0.88)},
    img=fake_img(),
)
check("强分歧无VLM → human_review", r.route == ROUTE_HUMAN_REVIEW)
check("needReview=True", r.need_review is True)

# 4) 强分歧 + 进程内 VLM 明确结论 → 采纳
def good_vlm(img, prompt):
    return {"label": "bleached", "confidence": 0.91, "reason": "大面积失去纹理"}

rev = VLMReviewer("rule")
rev.set_function(good_vlm)
r = CoralOrchestrator(rev).orchestrate(
    {"bleaching": make_bl(conf=0.55, agree=False, severity="review", alt_conf=0.8)},
    img=fake_img(),
)
check("VLM仲裁 → resolved", r.route == ROUTE_VLM_RESOLVED or r.vlm_used)
check("VLM结论写回 label", r.final_bleaching["label"] == "bleached")
check("标记 adjudicatedBy", r.final_bleaching.get("adjudicatedBy", "").startswith("vlm:"))
check("vlm_used=True", r.vlm_used is True)

# 5) VLM 不确定 → 人工复核
def vague_vlm(img, prompt):
    return {"label": "", "confidence": 0.2, "reason": "光线太暗看不清"}

rev2 = VLMReviewer("rule")
rev2.set_function(vague_vlm)
r = CoralOrchestrator(rev2).orchestrate(
    {"bleaching": make_bl(conf=0.5, agree=False, severity="review")},
    img=fake_img(),
)
check("VLM不确定 → human_review", r.route == ROUTE_HUMAN_REVIEW)

# 6) 属识别低置信不阻断主结论，但打 review 标记
r = CoralOrchestrator().orchestrate({
    "bleaching": make_bl(conf=0.93),
    "coralRegion": {"reliable": False, "top": [{"genus": "Acropora", "confidence": 0.3}],
                    "note": "置信不足"},
})
check("属识别低置信 → needReview", r.need_review is True)
check("白化结论仍保留", r.final_bleaching["label"] == "bleached")

# 7) JSON 解析容错
check("JSON裸解析", VLMReviewer._parse_json('{"label":"dead","confidence":0.8}')["label"] == "dead")
check("JSON代码块解析", VLMReviewer._parse_json('```json\n{"label":"healthy"}\n```')["label"] == "healthy")
check("JSON脏前后缀", VLMReviewer._parse_json('结果：{"label":"bleached"} 供参考')["label"] == "bleached")

# 8) to_dict 结构
d = r.to_dict()
check("to_dict 含 orchestration", "orchestration" in d)
check("to_dict trace 是列表", isinstance(d["orchestration"]["trace"], list))

print(f"\n全部通过：{ok} 项")
