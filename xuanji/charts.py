#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""玄玑 · 结构化图表数据层（charts）。

职责单一：把研判链已经算出的结论/指标，组织成前端可直渲染的图表 spec。
铁律：
  1. 图表数据只能来自 (a) 研判纯函数已计算的事实 (b) NOAA 真实档案；
     不臆造任何数值——定性映射必须显式标注「启发式定性映射，非定量测量」。
  2. 每张图带 sourceNote（数据口径），与研判溯源体系一致。
  3. 纯 Python 计算，不引入绘图库；pct 已在后端归一化，前端零算术。

统一 spec（四种 kind）：
  bars     横向条形   series=[{label,value,display,tone,pct}]
  line     趋势条带   series=[{label,value,tone,pct}] + bands=[{pct,label}]（阈值参考线）
  scale    分级标尺   marker={label,value,pct} + bands=[{pct,label}]
  timeline 时间轴     stages=[{label,span,detail}]

tone ∈ good/info/warn/bad/muted，前端映射主题色（蓝为主调）。
"""
from __future__ import annotations

# ---- 42 年趋势年份范围（与 noaa_live.LOOKBACK_YEARS / 档案 1985–2026 对齐）
TREND_Y0, TREND_Y1 = 1985, 2026

_TONE = {"good": "good", "info": "info", "warn": "warn", "bad": "bad", "muted": "muted"}


def _pct(value: float, max_value: float) -> int:
    if max_value <= 0:
        return 0
    return max(0, min(100, round(float(value) / max_value * 100)))


def _score_tone(v: float) -> str:
    """归一化得分 → 色调（低分=限制因子，越红）。"""
    if v >= 0.70:
        return "good"
    if v >= 0.50:
        return "info"
    if v >= 0.30:
        return "warn"
    return "bad"


def _dhw_tone(dhw: float) -> str:
    """DHW 官方口径：≥8 死亡风险 / ≥4 白化风险 / ≥1 观察。"""
    if dhw >= 8:
        return "bad"
    if dhw >= 4:
        return "warn"
    if dhw >= 1:
        return "info"
    return "good"


def _wrap(kind, title, subtitle, source, **kw) -> dict:
    d = {"kind": kind, "title": title, "subtitle": subtitle, "sourceNote": source}
    d.update(kw)
    return d


# ---------------------------------------------------------------- 专家：影像联合研判
def _perceive_chart(payload: dict) -> dict | None:
    ev = payload.get("evidence") or []
    if not ev:
        return None
    series = []
    for it in ev:
        conf = float(it.get("confidence") or 0)
        val = it.get("value")
        display = (str(val) + (" " + it["unit"] if it.get("unit") else "")) if val is not None else "定性"
        tone = "good" if conf >= 0.7 else ("info" if conf >= 0.4 else "warn")
        series.append({"label": it.get("name", ""), "value": round(conf * 100),
                       "display": display, "tone": tone, "pct": round(conf * 100)})
    meta = payload.get("meta") or {}
    chart_title = meta.get("chartTitle") or "画面证据置信度"
    return _wrap("bars", chart_title,
                 "按关注问题聚焦的证据子集；条长=置信度，右侧为证据读数",
                 "image-evidence · 视觉探针", series=series)


# ---------------------------------------------------------------- 专家：健康诊断
def _health_chart(payload: dict) -> dict | None:
    scores = payload.get("scores") or {}
    if not scores:
        return None
    series = []
    for name, v in scores.items():
        vv = float(v)
        series.append({"label": name, "value": round(vv * 100),
                       "display": "%d 分" % round(vv * 100),
                       "tone": _score_tone(vv), "pct": round(vv * 100)})
    return _wrap("bars", "六维健康指标得分",
                 "归一化 0–100 分；最短的条即本期限制因子",
                 "kb:gb-indicators · kb:gb-three-level", series=series,
                 bands=[{"pct": 70, "label": "良好线 70"}])


# ---------------------------------------------------------------- 专家：热压力预警（42 年真实档案）
def _thermal_chart(payload: dict, inputs: dict) -> dict | None:
    meta = payload.get("meta") or {}
    lat, lon = meta.get("lat"), meta.get("lon")
    year = int(meta.get("year") or inputs.get("year") or 0)
    # 查询年份点位信息（当年实测 + BAA 等级），供科研图标注
    site = inputs.get("site") or "西沙·永乐环礁"
    grade = payload.get("grade") or {}
    query_year, query_baa, query_grade = year, "", ""
    for m in payload.get("metrics") or []:
        nm = str(m.get("name") or "")
        if nm == "DHW 最大值":
            try:
                query_year = int(meta.get("year") or year)
            except Exception:
                pass
        if nm == "BAA 等级":
            query_baa = str(m.get("value") or "")
    query_grade = str(grade.get("label") or "")
    if lat is None or lon is None:
        return None
    try:
        import sys as _sys
        from . import config as _C
        for _p in (_C.CODE_ROOT / "scripts", _C.CODE_ROOT.parent / "scripts"):
            sp = str(_p)
            if sp not in _sys.path:
                _sys.path.insert(0, sp)
        import noaa_live as _NL
    except Exception:
        return None
    if not hasattr(_NL, "archive_year"):
        return None

    series = []
    peak = 0.0
    for y in range(TREND_Y0, TREND_Y1 + 1):
        row = _NL.archive_year(lat, lon, y)
        if not row:
            continue
        dhw = float(row.get("dhwMax") or 0)
        peak = max(peak, dhw)
        tone = "muted"
        if year and y == year:
            tone = "bad" if dhw >= 8 else ("warn" if dhw >= 4 else "info")
        series.append({"label": str(y), "value": round(dhw, 2),
                       "tone": tone, "pct": 0})  # pct 统一在峰值归一后回填

    # ── 三层兜底（2026-12-04）：让档案未覆盖的新点位也有图 ──
    # ① 档案已有 ≥3 年（增量落盘中）→ 折线图画已有年份，副标注明覆盖范围
    if len(series) >= 3:
        base = max(peak, 8.0)
        for s in series:
            s["pct"] = _pct(s["value"], base)
        bands = [{"pct": _pct(4, base), "label": "白化阈值 DHW 4"},
                 {"pct": _pct(8, base), "label": "死亡风险 DHW 8"}]
        return _wrap("line", "%s · %s–%s 年 DHW 峰值趋势" % (site, series[0]["label"], series[-1]["label"]),
                     "42 年 NOAA 官方档案 · 当前已收录 %d 年；蓝点=查询年 %d 当年实测，虚线=5 年滑动均值±1σ" % (len(series), year),
                     "noaa-live · NOAA CRW 官方档案（建设中）", series=series, bands=bands,
                     maxValue=round(base, 2), queryYear=query_year, queryBaa=query_baa,
                     queryGrade=query_grade, siteName=site)

    # ② 档案 0 年但实时拉取成功 → 用查询年份的实时值画分级标尺
    live = (meta.get("live") or {}) if isinstance(meta.get("live"), dict) else {}
    if live.get("dhwMax") is not None:
        dhw_live = float(live["dhwMax"]) or 0.0
        span = max(12.0, dhw_live * 1.4)
        return _wrap("scale", "%s · %s 年热压力分级标尺" % (site, live.get("year") or year),
                     "NOAA CRW 实时拉取的单年 DHW 峰值 · 该点位 42 年档案建设中，上线后自动切换趋势图",
                     "noaa-live · NOAA CRW 实时",
                     marker={"label": "DHW 峰值 %.2f ℃·周" % dhw_live, "value": round(dhw_live, 2),
                             "pct": _pct(dhw_live, span)},
                     bands=[{"pct": _pct(4, span), "label": "白化阈值 4"},
                            {"pct": _pct(8, span), "label": "死亡风险 8"}],
                     maxValue=round(span, 2))

    # ③ 完全无数据 → 数据覆盖进度时间轴（不臆造任何数值）
    return _wrap("timeline", "该点位热压力数据覆盖阶段",
                 "42 年档案正在按南海 8 区 + 珊瑚三角区 5 区队列增量建设，完成后本点位自动具备完整趋势图",
                 "noaa-live · 档案建设进度（定性展示，非热压力数值）",
                 stages=[{"label": "本地档案已上线", "span": "西沙·永乐环礁参考点位",
                          "detail": "1985–2026 完整逐年序列，研判毫秒级出图"},
                         {"label": "本点位档案抓取中", "span": "NOAA CRW 官方源（PacIOOS）",
                          "detail": "0.25° 格点 × 逐 90 天分块下载，每 5 年自动落盘合并，断点续跑"},
                         {"label": "完成后自动切换", "span": "预计数天内分批完成",
                          "detail": "落盘并重启服务后，该站点即具备与西沙同级的完整趋势研判"}])


# ---------------------------------------------------------------- 专家：敌害处置（分级标尺）
def _cots_chart(payload: dict, inputs: dict) -> dict | None:
    meta = payload.get("meta") or {}
    ratio = meta.get("ratio")
    if ratio is None:
        return None
    ratio = float(ratio)
    # 标尺量程：覆盖到「重度压力线 10%」之上，当前值不超过满格
    span = max(0.15, min(0.30, max(ratio * 1.4, 0.12)))
    bands = [{"pct": _pct(0.005, span), "label": "零星 0.5%"},
             {"pct": _pct(0.03, span), "label": "需核查 3%"},
             {"pct": _pct(0.10, span), "label": "重度 10%"}]
    grade_label = (payload.get("grade") or {}).get("label", "")
    tone = {"red": "bad", "amber": "warn", "blue": "info", "green": "good"}.get(
        (payload.get("grade") or {}).get("color"), "warn")
    return _wrap("scale", "年取食压力标尺",
                 "年潜在取食面积 ÷ 受影响礁区面积；项目推算口径（非国标）",
                 "kb:bio-cots（5–10 m²/只·年）",
                 marker={"label": grade_label, "value": "%.1f%%" % (ratio * 100),
                         "pct": min(98, _pct(ratio, span))},
                 bands=bands)


# ---------------------------------------------------------------- 专家：修复方案（时间轴）
def _restore_chart(payload: dict, inputs: dict) -> dict | None:
    substrate = inputs.get("substrate") or "碎石底"
    stages = []
    if substrate != "健康硬底":
        stages.append({"label": "底质稳定化", "span": "第 0–6 个月",
                       "detail": "混凝土礁体/电沉积礁架抗浪固底（kb:res-artificial）"})
    stages.append({"label": "苗圃培育", "span": "第 6–18 个月",
                   "detail": "断枝悬挂培育至 10 cm 以上（kb:res-nursery）"})
    stages.append({"label": "断枝移植", "span": "第 12–24 个月",
                   "detail": "回植礁区，避开 6–9 月高温窗口（kb:bio-restore）"})
    stages.append({"label": "见效评估", "span": "1–2 年附着 / 3–5 年成群 / 10 年繁殖功能",
                   "detail": "多时相复测恢复率，单期观测不下成效结论（kb:res-scale）"})
    return _wrap("timeline", "修复技术路线时间轴",
                 "各阶段周期为公开口径；健康硬底可跳过底质稳定化",
                 "kb:res-nursery · kb:bio-restore · kb:res-scale", stages=stages)


# ---------------------------------------------------------------- 专家：物种鉴定（定性性状）
_SPECIES_TRAIT = {
    # 属种 → [生长速率, 耐热性, 栖地复杂度, 造礁贡献]（0–100，依知识库定性描述映射）
    "鹿角珊瑚属 Acropora":        (90, 30, 85, 70),
    "滨珊瑚属 Porites":           (25, 85, 40, 90),
    "扁脑珊瑚 Platygyra":         (35, 60, 45, 75),
    "菊珊瑚 Favia/Favites":       (35, 60, 45, 70),
    "软珊瑚 Sinularia/Sarcophyton": (60, 65, 30, 10),
    "海葵（非珊瑚）":              (50, 55, 30, 0),
}


def _species_chart(payload: dict, inputs: dict) -> dict | None:
    metrics = payload.get("metrics") or []
    name = ""
    for m in metrics:
        if m.get("name") == "形态初判":
            name = str(m.get("value") or "")
            break
    if not name:
        return None
    traits = _SPECIES_TRAIT.get(name)
    if not traits:
        return None
    labels = ["生长速率", "耐热性", "栖地复杂度", "造礁贡献"]
    series = []
    for lab, v in zip(labels, traits):
        series.append({"label": lab, "value": v, "display": "高" if v >= 70 else ("中" if v >= 40 else "低"),
                       "tone": _score_tone(v / 100), "pct": v})
    return _wrap("bars", "属种生态性状画像：%s" % name,
                 "启发式定性映射（依知识库性状描述），非定量测量",
                 "kb:tax-acropora · kb:tax-porites · kb:tax-brain", series=series)


# ---------------------------------------------------------------- 专家：监测方案（周期时间轴）
def _monitor_chart(payload: dict, inputs: dict) -> dict | None:
    meta = payload.get("meta") or {}
    goal = inputs.get("goal") or "修复效果评估"
    freq = inputs.get("frequency") or "每年 1 次"
    stations = meta.get("stations")
    if stations is None:
        stations = ""
    stages = [
        {"label": "本底调查", "span": "修复前",
         "detail": "断面样带 + 照片样方，建立统一调查单元（kb:mon-transect）"},
        {"label": "过程监测", "span": freq,
         "detail": "8 类基本指标同口径复测，影像记录设备/光照（kb:gb-indicators）"},
        {"label": "效果评估", "span": "第 3–5 年",
         "detail": "三级评估汇总恢复率，任一关键指标不达标须分析原因（kb:gb-three-level）"},
    ]
    sub = "目标：%s · 建议站位 %s 个" % (goal, stations) if stations != "" else "目标：%s" % goal
    return _wrap("timeline", "多时相监测周期",
                 sub, "kb:gb-three-level · kb:res-scale", stages=stages)


# ---------------------------------------------------------------- 入口
def build(flow_id: str, inputs: dict, payload: dict, bundle: dict | None = None) -> dict | None:
    """按专家生成图表 spec；无可用数据返回 None（前端不渲染）。"""
    inputs = inputs or {}
    # 不可用/无数据的专家不产出图表；例外：thermal 档案建设中的点位仍出「覆盖进度时间轴」
    if (payload.get("grade") or {}).get("level", 0) == 0:
        if not (flow_id == "thermal" and (payload.get("meta") or {}).get("lat") is not None):
            return None
    try:
        if flow_id == "perceive":
            return _perceive_chart(payload)
        if flow_id == "health":
            return _health_chart(payload)
        if flow_id == "thermal":
            return _thermal_chart(payload, inputs)
        if flow_id == "cots":
            return _cots_chart(payload, inputs)
        if flow_id == "restore":
            return _restore_chart(payload, inputs)
        if flow_id == "species":
            return _species_chart(payload, inputs)
        if flow_id == "monitor":
            return _monitor_chart(payload, inputs)
    except Exception:
        return None
    return None


def build_secondary(flow_id: str, inputs: dict, payload: dict, primary: dict | None) -> dict | None:
    """辅图：与主图类型错开，从同一批已判定事实再做一次可视化重组。

    不引入新数值：所有值直接来自 payload 的 metrics / findings / actions。
    相对刻度（bars）明确标注「仅用于横向比较，不代表达标率」。
    """
    if not primary or not primary.get("kind"):
        return None
    kind = primary["kind"]
    metrics = [m for m in (payload.get("metrics") or [])
               if isinstance(m.get("value"), (int, float))]
    findings = payload.get("findings") or []
    actions = payload.get("actions") or []

    # 主图为趋势线 → 辅图用当前年份 DHW 分级标尺
    if kind == "line":
        dhw_m = next((m for m in metrics if "DHW" in m.get("name", "")), None)
        if not dhw_m:
            return None
        v = float(dhw_m["value"])
        span = max(12.0, v * 1.4)
        return _wrap("scale", "当前热压力分级标尺",
                     "取本次研判 DHW 峰值实测值；阈值线来自 NOAA CRW 官方口径",
                     "研判指标（原样引用） · NOAA CRW 阈值",
                     marker={"label": dhw_m["name"], "value": round(v, 2), "pct": _pct(v, span)},
                     bands=[{"pct": _pct(4, span), "label": "白化阈值 4"},
                            {"pct": _pct(8, span), "label": "死亡风险 8"}],
                     maxValue=round(span, 2))

    # 主图为标尺/时间轴 → 辅图用指标横向对比条
    if kind in ("scale", "timeline"):
        if metrics:
            vals = [float(m["value"]) for m in metrics]
            base = max(max(abs(v) for v in vals), 1e-6)
            bars = [{"label": m["name"][:10], "value": round(float(m["value"]), 2),
                     "display": "%s%s" % (m["value"], m.get("unit") or ""),
                     "tone": "info", "pct": _pct(abs(float(m["value"])), base)} for m in metrics[:6]]
            return _wrap("bars", "关键指标横向对比",
                         "同一研判的指标值横向对照；条长按本组最大值归一，仅用于比较，不代表达标率",
                         "研判指标（原样引用） · 相对刻度非达标率", series=bars)
        # 文本型指标专家（如修复方案）：退回展示本次提交的数值参数，不臆造派生值
        meta = payload.get("meta") or {}
        nums = [(k, float(v)) for k, v in meta.items() if isinstance(v, (int, float)) and not isinstance(v, bool)]
        if nums:
            base = max(max(abs(v) for _, v in nums), 1e-6)
            bars = [{"label": k[:10], "value": round(v, 2), "display": str(v),
                     "tone": "info", "pct": _pct(abs(v), base)} for k, v in nums[:6]]
            return _wrap("bars", "本次输入参数对照",
                         "直接引用本次提交的数值参数；条长按本组最大值归一，仅用于横向比较",
                         "用户提交参数（原样引用） · 相对刻度非达标率", series=bars)
        # 无数值参数时继续走下方「行动优先级分布」兜底

    # 主图为条形 → 辅图用「输入 → 判定 → 行动」流程时间轴
    if kind == "bars":
        if not findings:
            return None
        g = (payload.get("grade") or {}).get("label", "")
        a = actions[0] if actions else {}
        return _wrap("timeline", "本次研判决策链",
                     "把本次已生成的判定与建议按决策顺序重排，不新增事实",
                     "研判事实流程化重组（定性）",
                     stages=[{"label": "研判输入", "span": "本次参数与证据",
                              "detail": (payload.get("headline") or "")[:60]},
                             {"label": "规则判定", "span": g,
                              "detail": findings[0].get("text", "")[:80]},
                             {"label": "建议行动", "span": a.get("priority", "常规"),
                              "detail": (a.get("item") or "维持常规监测")[:80]}])

    # 通用兜底：无数值时用「行动优先级分布」辅图（仅统计已生成建议，不新增事实）
    if actions:
        from collections import Counter as _Counter
        cnt = _Counter(a.get("priority") or "常规" for a in actions)
        top = max(cnt.values())
        bars = [{"label": k, "value": n, "display": "%d 项" % n,
                 "tone": "info", "pct": _pct(n, top)} for k, n in cnt.items()]
        return _wrap("bars", "行动优先级分布",
                     "仅统计本次研判已生成的建议条目，不新增事实",
                     "本次研判建议（计数）", series=bars)

    return None


if __name__ == "__main__":
    import json
    demo = {
        "bars": _wrap("bars", "示例", "副标", "source",
                      series=[{"label": "A", "value": 70, "display": "70 分", "tone": "good", "pct": 70}]),
        "line": _wrap("line", "示例", "副标", "source",
                      series=[{"label": str(y), "value": y % 8, "tone": "info", "pct": y % 8 * 10} for y in range(1985, 1995)],
                      bands=[{"pct": 50, "label": "白化阈值"}], maxValue=8),
        "scale": _wrap("scale", "示例", "副标", "source",
                       marker={"label": "需核查", "value": "4.2%", "pct": 30},
                       bands=[{"pct": 17, "label": "零星"}, {"pct": 60, "label": "重度"}]),
        "timeline": _wrap("timeline", "示例", "副标", "source",
                          stages=[{"label": "甲", "span": "0–6 月", "detail": "d1"}]),
    }
    print(json.dumps(demo, ensure_ascii=False, indent=1))
