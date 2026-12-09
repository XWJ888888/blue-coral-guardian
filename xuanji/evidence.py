#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""玄玑 · 多模态证据总线（Multimodal Evidence Bus）。

同类专业模型的共同范式（瑶华 / CoralVQA / OceanGPT-o / NOAA CRW）：
    图像 / 视频帧 → 视觉工具链抽取结构化证据 → 领域知识增强推理 → 可溯源结论。
服务器上已有完整轻量视觉链（/analyze），输出覆盖度、白化、属种、礁栖生物、
多目标框、敌害严重度、NOAA 热压力、国标评估，但此前无法进入玄玑专家系统。

本模块负责「证据规范化 + 输入回填」，是视觉与推理之间的桥：
  1. from_analysis(body) 把 /analyze 的异构输出标准化为 EvidenceBundle，
     每项证据带 value / confidence / source / probe / basis / caveat；
  2. infer_inputs(bundle, flow_id, user_inputs) 把视觉证据自动回填成专家输入，
     用户手填优先，视觉只做预填；受专业护栏约束的字段绝不从单张照片回填。

铁律（沿用 cots_assess 的专业护栏）：
  · 单张照片证明「画面里有什么」，不等于「区域处于什么状态」；
  · 每个证据标注来源与置信度，低置信度证据显式标注需人工复核；
  · 本模块不臆造结论，数值判定仍由 workbench 的确定性规则完成。
"""
from __future__ import annotations

# 白化等级 → 0–4 序数（统一白化真相源口径）
BLEACH_INDEX = {
    "健康": 0, "正常": 0, "无白化": 0,
    "轻度白化": 1, "轻度": 1,
    "中度白化": 2, "中度": 2,
    "重度白化": 3, "重度": 3,
    "死亡": 4, "白化死亡": 4,
}

# 视觉证据 → 专家输入字段的映射（只映射语义完全对应、可复核的字段）
# 值：(证据 key, 缩放系数)。受护栏约束字段（如敌害密度）刻意不列入。
INFER_MAP = {
    "health": {
        "liveCover": ("live_cover", 1.0),        # 活珊瑚覆盖度 ← 分割覆盖度
        "algaeCover": ("algae_cover", 1.0),      # 大型藻类覆盖度 ← 底质构成
    },
    "species": {
        "color": ("visual_color", 1.0),          # 现场颜色 ← 白化/健康色判读
    },
    # thermal 的 site/year 走 meta，不在此列；cots 的 density 严禁由单图回填。
}

# 依据形态推断的属 → 专家「群体形态」选项（启发式，仅作预填，标注来源）
GENUS_MORPH = {
    "acropora": "分枝状/桌形", "montipora": "分枝状/桌形",
    "porites": "团块状巨大", "favia": "蜂窝状杯体", "favites": "蜂窝状杯体",
    "platygyra": "迷宫状纹路", "sinularia": "软体随水摇曳",
    "sarcophyton": "软体随水摇曳", "lobophytum": "软体随水摇曳",
}


def _dig(d, *path, default=None):
    """防御式取嵌套字典，任何一层缺失都返回 default。"""
    cur = d
    for p in path:
        if not isinstance(cur, dict):
            return default
        cur = cur.get(p)
        if cur is None:
            return default
    return cur


def _num(v, default=None):
    try:
        if v is None or v == "":
            return default
        return float(v)
    except (TypeError, ValueError):
        return default


def _pct(v, default=None):
    """兼容 0–1 小数与 0–100 百分数两种口径。"""
    n = _num(v, None)
    if n is None:
        return default
    return round(n * 100, 1) if n <= 1.5 else round(n, 1)


def _item(key, name, value, unit, confidence, source, probe, basis, caveat="",
          level=None, extra=None):
    it = {
        "key": key, "name": name, "value": value, "unit": unit or "",
        "confidence": round(max(0.0, min(1.0, float(confidence or 0))), 3),
        "source": source, "probe": probe, "basis": basis, "caveat": caveat,
    }
    if level is not None:
        it["level"] = level
    if extra:
        it.update(extra)
    return it


def from_analysis(body, meta=None):
    """把 /analyze 的完整返回 → 标准化证据包。

    body : /analyze 的 JSON 响应（成功识别的 body，含 cover/bleaching/
           coralRegion/species/fauna/climate/multiTargets/predatorAlert 等）。
    meta : 可选，外部补充的坐标/站点/年份。
    """
    body = body or {}
    items = []

    if not (body.get("success") or body.get("cover") or body.get("coralRegion")
            or body.get("predatorAlert")):
        return {"available": False, "reason": "未提供有效的识别结果（/analyze body）",
                "items": [], "byKey": {}, "recommendedFlows": []}

    # ---------- 覆盖度证据 ----------
    alive = _pct(_dig(body, "cover", "alivePct"))
    total = _pct(_dig(body, "cover", "coralTotalPct"))
    if alive is not None or total is not None:
        items.append(_item(
            "live_cover", "活珊瑚覆盖度", alive if alive is not None else total, "%",
            0.75, "image", "cover.alivePct / coralTotalPct",
            "轻量视觉分割覆盖度估计",
            "单帧图像估计，不能替代样带线截距法的调查单元实测；需人工复核",
            extra={"coralTotalCover": total}))
    algae = _pct(_dig(body, "cover", "algaePct") or _dig(body, "healthComposition", "algaePct"))
    if algae is not None:
        items.append(_item(
            "algae_cover", "大型藻类覆盖度", algae, "%", 0.6, "image",
            "cover.algaePct / healthComposition", "底质构成视觉估计",
            "藻类与死珊瑚/沉积物在单帧图像中易混淆，需现场复核"))

    # ---------- 白化证据 ----------
    uni = body.get("unifiedBleach") or {}
    grade = _dig(body, "agent", "bleachGrade") or {}
    bleach_level = uni.get("level") or grade.get("level") or ""
    bleach_sev = uni.get("severity")
    if bleach_level:
        idx = BLEACH_INDEX.get(str(bleach_level), 0)
        items.append(_item(
            "bleach_level", "白化等级", bleach_level, "", 0.8, "model",
            "unifiedBleach.level / agent.bleachGrade", "统一白化真相源",
            "白化分级基于图像颜色与纹理，短时褪色与死亡需结合热应激持续时间区分",
            level=bleach_level, extra={"severity": bleach_sev, "index": idx}))
        # 白化等级 → 现场颜色判读（供物种专家预填）
        visual_color = "苍白/白化" if idx >= 1 else "棕褐"
        items.append(_item(
            "visual_color", "现场颜色判读", visual_color, "", 0.7, "derived",
            "unifiedBleach.level → color", "白化等级派生的颜色线索",
            "派生线索，不改变图像识别证据本身"))

    # ---------- 属种证据 ----------
    sp = _dig(body, "species", "top1") or {}
    if not sp and body.get("cotsSuppressSpecies"):
        sp = {}  # 海星画面下珊瑚种级结论不可信，不采信
    region_top = (_dig(body, "coralRegion", "top") or [{}])[0]
    sp_name = sp.get("nameCn") or region_top.get("genusCn") or ""
    sp_sci = sp.get("scientificName") or region_top.get("genus") or ""
    if sp_name:
        conf = _num(sp.get("confidence"), _num(region_top.get("confidence"), 0.6)) or 0.6
        sp_level = sp.get("level") or ("属" if region_top.get("genusCn") else "")
        items.append(_item(
            "dominant_species", "画面主导属种", sp_name, "", conf, "image",
            "species.top1 / coralRegion.top", "轻量视觉属种识别 + 自有图鉴库校验",
            "属级结论可靠；种级须结合骨骼/显微特征复核" if conf < 0.5 else "属级初判，种级需形态复核",
            extra={"scientificName": sp_sci, "level": sp_level}))
        genus = str(region_top.get("genus") or sp.get("genus") or "").strip().lower()
        morph = GENUS_MORPH.get(genus)
        if morph:
            items.append(_item(
                "visual_morph", "画面群体形态", morph, "", conf, "derived",
                "coralRegion.top.genus → morph", "属名派生的形态启发式线索",
                "派生线索，仅作物种专家预填"))

    # ---------- 敌害证据（严重度 + 画面可见只数，不含密度） ----------
    pa = body.get("predatorAlert") or {}
    if pa.get("hit") or _dig(body, "cotsGuard", "hit"):
        items.append(_item(
            "cots_alert", "棘冠海星预警", pa.get("levelLabel") or "重点关注", "",
            _num(_dig(body, "cotsGuard", "prob"), _num(pa.get("confidence"), 0.9)) or 0.9,
            "image", "predatorAlert / cotsGuard.check", "专用 EfficientNet-B0 二分类 + 多因子研判",
            "单张照片证明存在敌害，不等于区域暴发；定级需样带密度普查确认",
            level=pa.get("levelKey"),
            extra={"riskScore": pa.get("riskScore"), "capped": pa.get("capped"),
                   "visibleCount": _dig(pa, "feeding", "visibleCount")}))

    # ---------- 礁栖生物证据 ----------
    fauna = body.get("fauna") or {}
    fa_top = fauna.get("top1") or (_dig(fauna, "candidates") or [{}])[0]
    fa_name = fa_top.get("nameCn") if isinstance(fa_top, dict) else ""
    if fa_name:
        items.append(_item(
            "fauna_top", "伴生礁栖生物", fa_name, "",
            _num(fa_top.get("confidence"), 0.6) or 0.6, "image", "fauna.top1",
            "礁栖生物探针识别", "鱼类/底栖动物为伴生线索，不直接代表珊瑚健康等级"))

    # ---------- 热压力证据（NOAA 权威格点档案） ----------
    cl = body.get("climate") or {}
    dhw = _num(cl.get("dhwMax"), None)
    baa = cl.get("baa")
    if dhw is not None or baa is not None:
        items.append(_item(
            "thermal", "NOAA 热压力", "DHW %s ℃·周" % (dhw if dhw is not None else "—"), "",
            0.95, "runtime", "climate.dhwMax / baa", "NOAA CRW 5km 逐格点档案",
            "格点年度峰值非潜水点位实测；30–60 km 内视为邻域参考",
            extra={"dhw": dhw, "baa": baa, "baaLabel": cl.get("baaLabel")}))

    # ---------- 国标评估证据 ----------
    gb = body.get("gbAssessment") or {}
    if gb:
        items.append(_item(
            "gb_assessment", "国标健康评估", gb.get("grade") or gb.get("label") or "已评估", "",
            0.8, "model", "gbAssessment", "GB/T 45025-2024 指标级评估",
            "图幅自动评估，不替代专家站位复核", extra={"score": gb.get("score")}))

    # ---------- 画面元信息 ----------
    mt = body.get("multiTargets") or {}
    dets = mt.get("detections") or []
    ann = mt.get("annotatedUrl") or ""
    scene = (_dig(body, "sceneOptimization", "sceneLabel")
             or _dig(body, "scene", "sceneLabel") or "")
    image_meta = {
        "annotatedUrl": ann,
        "targetCount": len(dets),
        "summary": mt.get("summary") or "",
        "scene": scene,
        "lat": _num(body.get("lat"), None) or _num((meta or {}).get("lat"), None),
        "lon": _num(body.get("lon"), None) or _num((meta or {}).get("lon"), None),
        "siteName": body.get("siteName") or (meta or {}).get("siteName") or "",
        "year": body.get("year") or (meta or {}).get("year"),
    }
    by_key = {it["key"]: it for it in items}

    # ---------- 推荐专家（按证据驱动，体现「图像决定走哪条推理链」） ----------
    rec = ["perceive"]
    if "cots_alert" in by_key:
        rec += ["cots", "health"]
    if "bleach_level" in by_key or "thermal" in by_key:
        rec += ["thermal", "health", "restore"]
    if "dominant_species" in by_key:
        rec += ["species", "restore"]
    dedup = []
    for x in rec:
        if x not in dedup:
            dedup.append(x)
    rec = dedup

    return {
        "available": True, "items": items, "byKey": by_key,
        "recommendedFlows": rec, "imageMeta": image_meta,
        "summary": evidence_summary(items),
    }


def evidence_summary(items):
    """生成供语言组织层阅读的证据文本（只陈述证据，不推断结论）。"""
    lines = []
    for it in items or []:
        val = it.get("value")
        unit = (" " + it["unit"]) if it.get("unit") else ""
        conf = int((it.get("confidence") or 0) * 100)
        lines.append("- %s：%s%s（置信 %d%%，来源 %s）%s" % (
            it.get("name"), val, unit, conf, it.get("source"),
            "｜" + it["caveat"] if it.get("caveat") else ""))
    return "\n".join(lines)


def infer_inputs(bundle, flow_id, user_inputs=None):
    """视觉证据 → 专家输入参数。

    返回 (inputs, provenance)：
      inputs     合并后的输入（用户手填 > 视觉预填 > 各专家默认值）
      provenance 每个字段来源：user / image:<probe> / default
    """
    ui = dict(user_inputs or {})
    inputs, prov = {}, {}
    mapping = INFER_MAP.get(flow_id, {})

    for key, (ev_key, scale) in mapping.items():
        # 用户显式输入优先（0 是合法值，不能用 falsy 判断）
        if key in ui and ui[key] not in (None, ""):
            inputs[key] = ui[key]
            prov[key] = "user"
            continue
        ev = (bundle or {}).get("byKey", {}).get(ev_key)
        if ev and ev.get("value") is not None:
            try:
                inputs[key] = round(float(ev["value"]) * scale, 2)
            except (TypeError, ValueError):
                inputs[key] = ev["value"]
            prov[key] = "image:" + ev.get("probe", ev_key)

    # 补齐用户其余字段
    for k, v in ui.items():
        if k not in inputs:
            inputs[k] = v
            prov[k] = "user"
    return inputs, prov


def used_evidence(bundle, flow_id):
    """本轮专家实际使用了哪些视觉证据（用于输出卡片与溯源展示）。"""
    keys = {m[0] for m in INFER_MAP.get(flow_id, {}).values()}
    if flow_id == "perceive":
        return list((bundle or {}).get("items") or [])
    return [it for it in (bundle or {}).get("items", []) if it["key"] in keys]


if __name__ == "__main__":
    import json
    demo = {
        "success": True,
        "cover": {"alivePct": 0.32, "coralTotalPct": 0.41, "algaePct": 0.18},
        "coralRegion": {"top": [{"genus": "Acropora", "genusCn": "鹿角珊瑚", "confidence": 0.72}]},
        "species": {"top1": {"nameCn": "鹿角珊瑚", "scientificName": "Acropora", "confidence": 0.72, "level": "属"}},
        "unifiedBleach": {"level": "中度白化", "severity": 2},
        "climate": {"dhwMax": 4.2, "baa": 3},
        "multiTargets": {"detections": [1, 2], "annotatedUrl": "/annotated/demo.jpg"},
    }
    b = from_analysis(demo)
    print(json.dumps({"summary": b["summary"], "flows": b["recommendedFlows"],
                      "health_inputs": infer_inputs(b, "health")[0]},
                     ensure_ascii=False, indent=2))
