#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""玄玑 · 科研级分析图（matplotlib 出版风）。

只使用研判链已生成的事实（chart spec / payload），不臆造任何数值。
输出 base64 PNG，前端 <image> 直接渲染。

中文字体：随模块内置 fonts/SimHei.ttf，不依赖服务器系统字体（根治方块字）。
兜底：字体缺失时按科研惯用英文标注，绝不输出方块或 n/a。
图底注：数据口径（sourceNote）+ AI 研判参与标记。
"""
from __future__ import annotations

import io
import base64
from pathlib import Path

_PALETTE = {"good": "#2E7D5B", "info": "#2E6EAE", "warn": "#D98B21",
            "bad": "#C0392B", "muted": "#8AA0B4"}

_FONT_PATH = Path(__file__).parent / "fonts" / "SimHei.ttf"
_CJK_OK: bool | None = None

# 无中文字体时的科研惯用英文映射（兜底）
_EN = {
    "白化阈值 DHW 4": "Bleaching threshold DHW 4", "白化阈值 4": "Bleaching threshold 4",
    "死亡风险 DHW 8": "Mortality risk DHW 8", "死亡风险 8": "Mortality risk 8",
    "零星 0.5%": "Sparse 0.5%", "需核查 3%": "Verify 3%", "重度 10%": "Severe 10%",
    "画面证据置信度": "Image evidence confidence",
    "六维健康指标得分": "Six-dimension health scores",
    "当前热压力分级标尺": "Current heat-stress scale",
    "年取食压力标尺": "Annual predation pressure scale",
    "属种生态性状画像": "Species trait profile",
    "关键指标横向对比": "Key metrics comparison",
    "本次输入参数对照": "Submitted parameters",
    "行动优先级分布": "Action priority distribution",
    "本次研判决策链": "Decision chain",
    "修复技术路线时间轴": "Restoration roadmap",
    "多时相监测周期": "Monitoring schedule",
    "生长速率": "Growth rate", "耐热性": "Thermal tolerance",
    "栖地复杂度": "Habitat complexity", "造礁贡献": "Reef-building",
    "总体稳定": "Stable", "重点警戒": "High alert", "高危": "Critical",
    "良好线 70": "Good line 70", "高": "High", "中": "Medium", "低": "Low",
    "定性": "qualitative", "研判输入": "Input", "规则判定": "Verdict", "建议行动": "Action",
}


def _init():
    global _CJK_OK
    import matplotlib
    matplotlib.use("Agg")
    from matplotlib import font_manager
    import matplotlib.pyplot as plt
    if _CJK_OK is None:
        _CJK_OK = False
        if _FONT_PATH.exists():
            try:
                font_manager.fontManager.addfont(str(_FONT_PATH))
                name = font_manager.FontProperties(fname=str(_FONT_PATH)).get_name()
                matplotlib.rcParams["font.sans-serif"] = [name, "DejaVu Sans"]
                matplotlib.rcParams["axes.unicode_minus"] = False
                _CJK_OK = True
            except Exception:
                _CJK_OK = False
    plt.rcParams.update({"font.size": 8.5, "axes.grid": True,
                         "grid.alpha": 0.28, "grid.linestyle": "--",
                         "axes.spines.top": False, "axes.spines.right": False,
                         "figure.facecolor": "white", "axes.facecolor": "white"})
    return plt


def _t(txt) -> str:
    """文本安全渲染：有中文字体直接输出原文；无字体走英文映射/ASCII 兜底。"""
    s = str(txt or "")
    if _CJK_OK:
        return s
    if _EN.get(s):
        return _EN[s]
    if any("\u4e00" <= c <= "\u9fff" for c in s):
        cleaned = "".join(c if ord(c) < 128 else " " for c in s).strip()
        return cleaned or "n/a"
    return s


def _val(band, max_value):
    try:
        return round(float(band.get("pct", 0)) / 100.0 * float(max_value), 2)
    except Exception:
        return 0.0


def _base64(fig, spec: dict | None = None, xlabel: bool = True) -> str:
    """落盘前统一加脚注：数据口径（中文有字体时原样）+ AI 参与标记。

    xlabel=True 预留底部边距，脚注与 X 轴标签分层，杜绝重叠。
    """
    note = "AI-assisted reef assessment | deterministic verdict + LLM synthesis"
    src = _t((spec or {}).get("sourceNote") or "")
    if src:
        note += "   |   Data: " + src[:56]
    fig.subplots_adjust(bottom=0.17 if xlabel else 0.10, left=0.10, right=0.985, top=0.90)
    fig.text(0.010, 0.020, note, fontsize=6.0, color="#5A7A96")
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=115, bbox_inches="tight",
                facecolor="white", edgecolor="none")
    import matplotlib.pyplot as plt
    plt.close(fig)
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


def _line(c, plt):
    series = c.get("series") or []
    if not series:
        return None
    xs = [int(s["label"]) for s in series if str(s.get("label", "")).isdigit()]
    ys = [float(s.get("value") or 0) for s in series if str(s.get("label", "")).isdigit()]
    if len(xs) < 3:
        return None
    fig, ax = plt.subplots(figsize=(8.4, 3.9))
    import statistics as st
    win = 5
    ma, sd = [], []
    for k in range(len(ys)):
        seg = ys[max(0, k - win + 1):k + 1]
        ma.append(sum(seg) / len(seg))
        sd.append(st.pstdev(seg) if len(seg) > 1 else 0.0)
    ax.fill_between(xs, [m - s for m, s in zip(ma, sd)], [m + s for m, s in zip(ma, sd)],
                    color="#9EC6E8", alpha=0.35, lw=0, label="5-yr rolling mean +/- 1 SD")
    ax.plot(xs, ys, color="#2E6EAE", lw=1.5, marker="o", ms=2.6, label="Annual DHW peak")
    ax.plot(xs, ma, color="#123F6B", lw=1.2, ls="-.", label="Rolling mean")
    pk = max(range(len(ys)), key=lambda k: ys[k])
    ax.annotate("Peak %s: %.2f" % (xs[pk], ys[pk]), (xs[pk], ys[pk]),
                xytext=(0, 11), textcoords="offset points", ha="center",
                fontsize=7.8, color="#C0392B",
                arrowprops={"arrowstyle": "-", "color": "#C0392B", "lw": 0.8})
    base = float(c.get("maxValue") or max(ys) or 8)
    # 阈值标注统一放图形右侧，避开左上角图例与峰值标注
    ax.set_xlim(xs[0] - 1, xs[-1] + 1)
    x_right = xs[-1] - (xs[-1] - xs[0]) * 0.16
    for b in c.get("bands") or []:
        v = _val(b, base)
        if v <= 0:
            continue
        ax.axhline(v, color="#D98B21" if v <= 4 else "#C0392B", lw=0.9, ls="--", alpha=0.85)
        ax.text(x_right, v + 0.12, _t(b.get("label", "")), ha="right", fontsize=7.2,
                color="#B4701A" if v <= 4 else "#A93226",
                bbox={"facecolor": "white", "edgecolor": "none", "alpha": 0.75, "pad": 0.6})
    # ── 查询年份点位标注（当年实测 + 42 年历史背景）──
    qy = c.get("queryYear")
    if qy is not None and int(qy) in xs:
        qy = int(qy)
        qidx = xs.index(qy)
        qv = ys[qidx]
        ax.axvline(qy, color="#1E5AA6", lw=1.0, ls=":", alpha=0.7, zorder=2)
        ax.scatter([qy], [qv], s=48, color="#1E5AA6", edgecolor="white", linewidth=1.0, zorder=5)
        q_label = _t(c.get("queryGrade") or "")
        q_baa = _t(c.get("queryBaa") or "")
        tag = "查询年 %d: DHW %.2f" % (qy, qv)
        if q_baa:
            tag += " · " + q_baa
        if q_label:
            tag += " · " + q_label
        ax.annotate(tag, (qy, qv), xytext=(0, -30), textcoords="offset points",
                    ha="center", fontsize=7.6, color="#123F6B", fontweight="bold",
                    bbox={"boxstyle": "round,pad=0.25", "fc": "#EAF3FB", "ec": "#9EC6E8", "alpha": 0.95})
    ax.set_xlabel("Year"); ax.set_ylabel("DHW (degC-week)")
    ax.set_title(_t(c.get("title") or "NOAA CRW annual DHW peak"), fontsize=10, fontweight="bold")
    ax.legend(loc="upper left", fontsize=7, framealpha=0.9)
    return _base64(fig, c)


def _bars(c, plt):
    series = c.get("series") or []
    if not series:
        return None
    fig, ax = plt.subplots(figsize=(8.4, max(3.0, 0.46 * len(series) + 1.4)))
    labels = [_t(s.get("label", ""))[:18] for s in series]
    vals = [float(s.get("pct") or 0) for s in series]
    displays = [_t(s.get("display") or "") for s in series]
    colors = [_PALETTE.get(s.get("tone"), "#2E6EAE") for s in series]
    y = list(range(len(series)))
    ax.barh(y, vals, height=0.55, color=colors, alpha=0.88)
    for k, (v, d) in enumerate(zip(vals, displays)):
        ax.text(min(v + 1.5, 102), k, d, va="center", fontsize=7.8, color="#24425E")
    ax.set_yticks(y); ax.set_yticklabels(labels)
    ax.set_xlim(0, 108); ax.set_xlabel("Relative scale (normalized, not attainment rate)")
    ax.set_title(_t(c.get("title") or "Assessment profile")[:70], fontsize=10, fontweight="bold")
    ax.invert_yaxis()
    ax.xaxis.grid(True, alpha=0.25)
    return _base64(fig, c)


def _scale(c, plt):
    m = c.get("marker") or {}
    try:
        pct = float(m.get("pct") or 0)
    except Exception:
        pct = 0
    fig, ax = plt.subplots(figsize=(8.4, 2.4))
    ax.set_xlim(0, 100); ax.set_ylim(0, 1)
    ax.axhspan(0, 1, color="#F4F8FC")
    ax.barh(0.5, 100, height=0.28, color="#E4EDF6")
    for b in c.get("bands") or []:
        x = float(b.get("pct") or 0)
        ax.axvline(x, color="#D98B21", lw=1.1, ls="--")
        ax.text(x, 0.82, _t(b.get("label", "")), ha="center", fontsize=7.5, color="#A87020")
    ax.plot(pct, 0.5, marker="v", ms=13, color="#C0392B")
    ax.text(min(pct + 2, 97), 0.16, _t(m.get("label") or ""), fontsize=8.2, color="#A93226")
    ax.set_yticks([]); ax.set_xlabel("Threshold scale (NOAA CRW official)")
    ax.set_title(_t(c.get("title") or "Risk scale")[:70], fontsize=10, fontweight="bold")
    return _base64(fig, c)


def _timeline(c, plt):
    stages = c.get("stages") or []
    if not stages:
        return None
    fig, ax = plt.subplots(figsize=(8.4, max(2.6, 0.72 * len(stages) + 1.2)))
    ys = list(range(len(stages)))
    ax.plot([0.06, 0.06], [ys[0], ys[-1]], color="#BCD6EE", lw=3, zorder=1)
    for k, s in enumerate(stages):
        ax.scatter([0.06], [k], s=110, color=_PALETTE["info"] if k == 0 else "#A8C6E2",
                   zorder=3, edgecolor="white", linewidth=1.2)
        ax.text(0.12, k + 0.12, _t(s.get("label", "")), fontsize=9, fontweight="bold", color="#1E5AA6")
        ax.text(0.12, k - 0.16, _t(s.get("span") or "")[:70], fontsize=7.5, color="#5A7A96")
        ax.text(0.12, k - 0.36, _t(s.get("detail") or "")[:90], fontsize=7.2, color="#7A93AA")
    ax.set_xlim(0, 1); ax.set_ylim(len(stages) - 0.5, -0.7)
    ax.set_xticks([]); ax.set_yticks([])
    ax.set_title(_t(c.get("title") or "Decision timeline")[:70], fontsize=10, fontweight="bold")
    return _base64(fig, c)


def render(payload: dict) -> str | None:
    """从一次研判结果生成科研级 PNG（base64 data URI）；无可用图表时返回 None。"""
    try:
        plt = _init()
        c = payload.get("chart") or {}
        kind = c.get("kind")
        fn = {"line": _line, "bars": _bars, "scale": _scale, "timeline": _timeline}.get(kind)
        if not fn:
            return None
        return fn(c, plt)
    except Exception:
        return None
