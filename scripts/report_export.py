#!/usr/bin/env python
"""
中英文报告导出（PDF + 自包含 HTML）
============================================================
把 /priority 研判结果里的 report / reportEn（以及国标研判 gb_assessment）
导出为可在手机端直接下载打开的 PDF 与 HTML。

设计：
  · HTML：自包含（内联 CSS），手机浏览器直接打开，可分享/打印为 PDF
  · PDF ：reportlab 生成，注册 Windows 中文字体（simhei/simsun），
          缺库或缺字体时优雅降级（只出 HTML，不报错）
  · 中英双版：同一份数据渲染两种语言，数值一致
  · 无外部网络依赖，全部本地生成

用法：
    from report_export import export_report
    paths = export_report(result, out_dir, site_name="样例礁区")
    # -> {"html_zh":..., "html_en":..., "pdf_zh":..., "pdf_en":...}
"""
from __future__ import annotations

import html
import json
import os
import time
from pathlib import Path
from typing import Any

FONT_CANDIDATES = [
    r"C:\Windows\Fonts\simhei.ttf",
    r"C:\Windows\Fonts\msyh.ttc",
    r"C:\Windows\Fonts\simsun.ttc",
]


def _safe_name(s: str) -> str:
    return "".join(c if c.isalnum() or c in "-_" else "_" for c in str(s))[:40]


# ================================================================ 富 HTML 报告
# 面向保育人员：结论先行 + 图表化 + 通俗话术。纯文本报告仍保留在文末附录。
_BLUE = {
    "deep": "#083a78", "pri": "#0b5fbf", "l": "#1e88e5", "cyan": "#12b5d9",
    "ink": "#0c2237", "muted": "#5b7290", "line": "#dbe7f3", "bg": "#f1f7fc",
}


def _pct(v) -> str:
    try:
        return f"{float(v) * 100:.1f}%"
    except Exception:
        return "—"


def _bar(label: str, v01, color: str, note: str = "") -> str:
    """单行水平条形图（0~1 比例）。"""
    try:
        w = max(0.0, min(100.0, float(v01) * 100.0))
    except Exception:
        w = 0
    return (f"<div class='brow'><span class='bname'>{html.escape(label)}</span>"
            f"<div class='btrack'><div class='bfill' style='width:{w:.1f}%;background:{color}'></div></div>"
            f"<span class='bval'>{_pct(v01)}</span></div>"
            + (f"<div class='bnote'>{html.escape(note)}</div>" if note else ""))


def _grade_badge(label: str) -> str:
    """优先级等级 → 颜色徽章。"""
    l = str(label or "")
    color = "#1b7f3b" if ("低" in l or "Low" in l or "一般" in l) else (
        "#e65100" if ("中" in l or "Medium" in l or "高" in l or "High" in l) else "#c62828")
    return f"<span class='gbadge' style='background:{color}'>{html.escape(l or '—')}</span>"


def _rich_html(result: dict, analysis: dict, lang: str, title: str,
               meta: dict | None = None) -> str:
    """结论先行 + 图表化的报告 HTML（自包含、可直接打印为 PDF）。"""
    meta = meta or {}
    zh = (lang == "zh")
    cover = (analysis or {}).get("cover") or {}
    bl = (analysis or {}).get("bleaching") or {}
    cl = (analysis or {}).get("climate") or {}
    gb = (analysis or {}).get("gbAssessment") or {}
    verdict = (analysis or {}).get("verdict") or {}
    prio = result.get("gradeLabel") or gb.get("restorationPriority", {}).get("label") or ""

    def T(zh_s: str, en_s: str) -> str:
        return zh_s if zh else en_s

    parts: list[str] = [
        "<!DOCTYPE html><html lang='" + lang + "'><head><meta charset='utf-8'>",
        "<meta name='viewport' content='width=device-width,initial-scale=1'>",
        f"<title>{html.escape(title)}</title><style>",
        f":root{{--deep:{_BLUE['deep']};--pri:{_BLUE['pri']};--l:{_BLUE['l']};"
        f"--ink:{_BLUE['ink']};--muted:{_BLUE['muted']};--line:{_BLUE['line']};--bg:{_BLUE['bg']}}}",
        "*{box-sizing:border-box;margin:0;padding:0}",
        "body{font-family:-apple-system,'PingFang SC','Microsoft YaHei',system-ui,sans-serif;"
        "background:var(--bg);color:var(--ink);line-height:1.7;padding:20px 12px}",
        ".wrap{max-width:780px;margin:0 auto}",
        ".hero{background:linear-gradient(120deg,#06213f,#0a3a6e 55%,#0b5fbf);color:#fff;"
        "border-radius:18px;padding:24px 22px;margin-bottom:12px}",
        ".hero h1{font-size:21px;letter-spacing:.5px}",
        ".hero .sub{opacity:.85;font-size:12px;margin-top:4px}",
        ".concl{background:#fff;border-radius:14px;padding:14px 16px;margin-top:14px;"
        "border-left:4px solid var(--cyan);font-size:14px}",
        ".concl b{color:#ffd54f}",
        ".gbadge{display:inline-block;color:#fff;border-radius:999px;padding:3px 14px;"
        "font-size:13px;font-weight:700;margin-left:8px}",
        ".kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:10px;margin-bottom:12px}",
        ".kpi{background:#fff;border:1px solid var(--line);border-radius:14px;padding:12px 14px}",
        ".kpi .v{font-size:20px;font-weight:800;color:var(--pri)}",
        ".kpi .k{font-size:11px;color:var(--muted);margin-top:2px}",
        ".card{background:#fff;border:1px solid var(--line);border-radius:16px;padding:16px 18px;margin-bottom:12px}",
        ".card h2{font-size:15px;color:var(--deep);margin-bottom:10px;padding-left:9px;"
        "border-left:3px solid var(--l)}",
        ".brow{display:grid;grid-template-columns:96px 1fr 56px;gap:10px;align-items:center;"
        "font-size:12.5px;margin:7px 0}",
        ".bname{color:var(--muted)}.btrack{height:12px;background:#e9f1fa;border-radius:99px;overflow:hidden}"
        ".bfill{height:100%;border-radius:99px}.bval{text-align:right;font-weight:600}",
        ".bnote{font-size:11px;color:var(--muted);margin:-3px 0 4px 106px}",
        ".plain{white-space:pre-wrap;font-size:12.5px;line-height:1.8;color:#25405e;"
        "background:#f7fafd;border:1px solid var(--line);border-radius:10px;padding:12px}",
        "table{width:100%;border-collapse:collapse;font-size:12px}",
        "th,td{border:1px solid var(--line);padding:6px 9px;text-align:left;vertical-align:top}",
        "th{background:var(--bg);color:var(--deep)}",
        ".ok{color:#1b7f3b;font-weight:700}.no{color:#c62828;font-weight:700}",
        ".foot{margin-top:18px;font-size:11px;color:var(--muted);text-align:center}",
        ".acts li{margin:6px 0 6px 18px;font-size:13px}",
        "@media print{body{background:#fff;padding:0}.card,.hero{box-shadow:none;border-radius:12px}}",
        "</style></head><body><div class='wrap'>",
    ]

    # ---- Hero：结论先行（人话） ----
    one_line = result.get("oneLine") or ""
    if not one_line:
        # 自动拼一句话结论
        bt = bl.get("labelCn") or bl.get("label") or ""
        ct = _pct(cover.get("coralTotalPct"))
        bt_s = f"白化状态「{bt}」" if bt else ""
        one_line = T(
            f"本次照片识别：珊瑚总覆盖约 {ct}，{bt_s}；修复优先级评级「{prio or '—'}」。"
            f"建议结合下文行动清单安排巡查与修复。",
            f"Photo analysis: total coral cover ≈ {ct}, "
            f"bleaching \"{bl.get('label') or '—'}\"; restoration priority \"{prio or '—'}\".")
    parts.append("<div class='hero'>")
    parts.append(f"<h1>{html.escape(title)}{_grade_badge(prio)}</h1>")
    parts.append(f"<div class='sub'>{html.escape(str(meta.get('sub','')))}</div>")
    parts.append(f"<div class='concl'>💡 {T('一句话结论','One-line conclusion')}：<b>{html.escape(one_line)}</b></div>")
    parts.append("</div>")

    # ---- KPI 带 ----
    kpis = [
        (T("珊瑚总覆盖", "Total coral cover"), _pct(cover.get("coralTotalPct"))),
        (T("活珊瑚覆盖", "Live coral"), _pct(cover.get("alivePct"))),
        (T("白化占比（占珊瑚）", "Bleached share of coral"), _pct(cover.get("bleachingShareOfCoral"))),
        (T("白化判读", "Bleaching class"), str(bl.get("labelCn") or bl.get("label") or "—")),
        (T(f"DHW 峰值 {cl.get('year') or ''}", f"DHW peak {cl.get('year') or ''}"),
         str(cl.get("dhwMax") if cl.get("ok") else "—")),
        (T("官方预警等级", "Official BAA"), str(cl.get("baaLabel") or "—")),
    ]
    parts.append("<div class='kpis'>")
    for k, v in kpis:
        parts.append(f"<div class='kpi'><div class='v'>{html.escape(v)}</div>"
                     f"<div class='k'>{html.escape(k)}</div></div>")
    parts.append("</div>")

    # ---- 覆盖率构成（条形图） ----
    if cover:
        parts.append(f"<div class='card'><h2>{T('礁区构成（分割模型量化）','Reef composition (segmentation)')}</h2>")
        rows = [
            (T("健康活珊瑚", "Healthy live coral"), cover.get("alivePct"), "linear-gradient(90deg,#0b5fbf,#1e88e5)"),
            (T("部分白化", "Partially bleached"), cover.get("bleachedPct"), "#f59e0b"),
            (T("完全白化", "Fully bleached"), cover.get("fullyBleachedPct"), "#ef6c00"),
            (T("死亡珊瑚", "Dead coral"), cover.get("deadPct"), "#9e9e9e"),
            (T("藻类", "Algae"), cover.get("algaePct"), "#43a047"),
            (T("海草", "Seagrass"), cover.get("seagrassPct"), "#26c6da"),
            (T("其他底质", "Other substrate"), cover.get("substratePct"), "#a1887f"),
        ]
        for lab, v, c in rows:
            if v is not None:
                parts.append(_bar(lab, v, c))
        parts.append("</div>")

    # ---- 白化状态 ----
    if bl:
        conf = bl.get("confidence")
        conf_s = f"{conf}%" if conf is not None else "—"
        parts.append(f"<div class='card'><h2>{T('白化状态判读','Bleaching assessment')}</h2>")
        parts.append(f"<div style='font-size:22px;font-weight:800;color:var(--pri)'>"
                     f"{html.escape(str(bl.get('labelCn') or bl.get('label') or '—'))}"
                     f"<span style='font-size:13px;color:var(--muted);font-weight:500'>"
                     f"　{T('置信度','confidence')} {conf_s} · {html.escape(str(bl.get('model') or ''))}</span></div>")
        if (bl.get("consensus") or {}).get("reason"):
            parts.append(f"<div class='plain' style='margin-top:8px'>"
                         f"{html.escape(str(bl['consensus']['reason']))}</div>")
        parts.append("</div>")

    # ---- 种级鉴别 ----
    if verdict.get("nameCn") or verdict.get("scientificName"):
        nm = verdict.get("nameCn") or verdict.get("scientificName")
        parts.append(f"<div class='card'><h2>{T('种级鉴别（唯一定论）','Species-level ID')}</h2>")
        parts.append(f"<div style='font-size:20px;font-weight:800'>"
                     f"{html.escape(str(nm))} "
                     f"<i style='font-size:13px;color:var(--muted);font-weight:400'>"
                     f"{html.escape(str(verdict.get('scientificName') or ''))}</i></div>")
        if verdict.get("confidence") is not None:
            parts.append(f"<div style='font-size:12px;color:var(--muted);margin-top:4px'>"
                         f"{T('置信度','Confidence')} {_pct(verdict['confidence'])}"
                         f" · {T('正式记录建议按骨骼形态复核','verify by skeletal morphology for formal records')}</div>")
        parts.append("</div>")

    # ---- 气候 ----
    if cl.get("ok"):
        parts.append(f"<div class='card'><h2>{T('气候热压力（NOAA CRW 官方）','Thermal stress (NOAA CRW)')}</h2>")
        parts.append(_bar(T("热压力强度", "Stress level"),
                          min(float(cl.get("dhwMax") or 0) / 12.0, 1.0),
                          "linear-gradient(90deg,#e65100,#f59e0b)",
                          T(f"DHW {cl.get('dhwMax')} ℃·周：{cl.get('verdict') or ''}",
                            f"DHW {cl.get('dhwMax')} °C-weeks: {cl.get('verdict') or ''}")))
        parts.append(f"<div style='font-size:12.5px;margin-top:6px'>"
                     f"{T('当年官方白化预警等级','Official bleaching alert')}：<b>{html.escape(str(cl.get('baaLabel') or '—'))}</b>"
                     f" · DHW≥4 {T('天数','days')}: {cl.get('daysDhwGe4') or 0}"
                     f" · DHW≥8 {T('天数','days')}: {cl.get('daysDhwGe8') or 0}</div>")
        parts.append("</div>")

    # ---- 国标研判（表格化，替代 JSON dump） ----
    tla = ((gb.get("threeLevelAssessment") or {}).get("levels") or {}).get("indicator") or {}
    if gb.get("ok"):
        parts.append(f"<div class='card'><h2>{T('国标研判 · GB/T 45025-2024','GB/T 45025-2024 assessment')}</h2>")
        if tla.get("items"):
            parts.append(f"<div style='font-size:12.5px;margin-bottom:8px'>"
                         f"{T('可评估指标','Assessable indicators')}：<b class='ok'>"
                         f"{tla.get('assessableCount')}/{tla.get('totalCount')}</b>"
                         f" · {T('综合恢复率','Overall recovery rate')}：<b>"
                         f"{html.escape(str(tla.get('overallRecoveryRate') or '—'))}</b></div>")
            parts.append("<table><tr><th>" + T("指标", "Indicator") + "</th><th>"
                         + T("现值", "Value") + "</th><th>" + T("目标", "Target") + "</th><th>"
                         + T("恢复率", "Recovery") + "</th><th>" + T("评级", "Grade") + "</th></tr>")
            for it in tla["items"]:
                okc = "ok" if it.get("assessable") else "no"
                parts.append(
                    f"<tr><td>{html.escape(str(it.get('zh') or it.get('en') or ''))}</td>"
                    f"<td>{html.escape(str(it.get('value') or '—'))}{html.escape(str(it.get('unit') or ''))}</td>"
                    f"<td>{html.escape(str(it.get('target') or '—'))}</td>"
                    f"<td class='{okc}'>{html.escape(str(it.get('recoveryRate') or ('—' if it.get('assessable') else T('须人工', 'manual'))))}</td>"
                    f"<td>{html.escape(str(it.get('grade') or '—'))}</td></tr>")
            parts.append("</table>")
        rp = gb.get("restorationPriority") or {}
        if rp.get("label"):
            parts.append(f"<div style='margin-top:10px;font-size:13.5px'>"
                         f"{T('修复优先级','Restoration priority')}：<b>{html.escape(str(rp['label']))}</b>"
                         f"（{rp.get('score')} {T('分','pts')}）</div>")
            for r in (rp.get("reasons") or [])[:4]:
                parts.append(f"<div style='font-size:12px;color:var(--muted)'>· {html.escape(str(r))}</div>")
        parts.append("</div>")

    # ---- 行动建议 ----
    rest = (analysis or {}).get("restoration") or {}
    actions = rest.get("actions") or result.get("actions") or []
    if actions:
        parts.append(f"<div class='card'><h2>{T('下一步行动建议','Recommended actions')}</h2><ul class='acts'>")
        for a in actions[:6]:
            parts.append(f"<li>{html.escape(str(a))}</li>")
        parts.append("</ul></div>")

    # ---- 附录：完整文本报告 ----
    zh_text = result.get("report") or result.get("reportZh") or ""
    en_text = result.get("reportEn") or result.get("report_en") or ""
    body_text = zh_text if zh else en_text
    if body_text:
        parts.append(f"<div class='card'><h2>{T('附录 · 完整文字报告','Appendix · full text report')}</h2>"
                     f"<div class='plain'>{html.escape(body_text)}</div></div>")

    parts.append("<div class='foot'>蓝珊 · 珊瑚礁智能评估 · 决策支持参考，不替代 GB/T 45025-2024 专业评估结论"
                 "<br/>Blue Coral Guardian · decision support, not a certified assessment</div>")
    parts.append("</div></body></html>")
    return "\n".join(parts)


def build_html(title: str, lang: str, sections: list[tuple[str, str]],
               meta: dict | None = None) -> str:
    """生成自包含 HTML（内联 CSS，移动优先）。"""
    meta = meta or {}
    parts = [
        "<!DOCTYPE html><html lang='" + lang + "'><head><meta charset='utf-8'>",
        "<meta name='viewport' content='width=device-width,initial-scale=1'>",
        f"<title>{html.escape(title)}</title>",
        "<style>",
        ":root{--brand:#0f6e56;--ink:#1a2b28;--muted:#6b7d78;--line:#e2eae7;--bg:#f5f7f6}",
        "*{box-sizing:border-box;margin:0;padding:0}",
        "body{font-family:-apple-system,'PingFang SC','Microsoft YaHei',system-ui,sans-serif;",
        "background:var(--bg);color:var(--ink);line-height:1.7;padding:24px 16px}",
        ".wrap{max-width:760px;margin:0 auto;background:#fff;border-radius:16px;",
        "padding:28px 22px;box-shadow:0 2px 16px rgba(15,110,86,.08)}",
        "h1{font-size:21px;color:var(--brand);margin-bottom:4px}",
        ".sub{color:var(--muted);font-size:13px;margin-bottom:20px}",
        "h2{font-size:15px;margin:22px 0 10px;padding-left:10px;",
        "border-left:3px solid var(--brand)}",
        "pre{white-space:pre-wrap;word-break:break-word;font-family:inherit;",
        "font-size:13px;line-height:1.75;color:#2b3a37;background:#f7faf9;",
        "border:1px solid var(--line);border-radius:10px;padding:14px}",
        ".kv{display:flex;justify-content:space-between;padding:7px 0;",
        "border-bottom:1px solid var(--line);font-size:13px}",
        ".kv .k{color:var(--muted)}.kv .v{font-weight:600;text-align:right}",
        ".foot{margin-top:26px;font-size:11px;color:var(--muted);text-align:center}",
        "@media print{body{background:#fff;padding:0}.wrap{box-shadow:none}}",
        "</style></head><body><div class='wrap'>",
        f"<h1>{html.escape(title)}</h1>",
        f"<div class='sub'>{html.escape(str(meta.get('sub','')))}</div>",
    ]
    if meta.get("kvs"):
        parts.append("<div class='meta'>")
        for k, v in meta["kvs"]:
            parts.append(f"<div class='kv'><span class='k'>{html.escape(str(k))}</span>"
                         f"<span class='v'>{html.escape(str(v))}</span></div>")
        parts.append("</div>")
    for h, body in sections:
        parts.append(f"<h2>{html.escape(h)}</h2>")
        parts.append(f"<pre>{html.escape(str(body))}</pre>")
    parts.append("<div class='foot'>蓝珊 · 珊瑚礁智能评估 · 决策支持参考，不替代专业评估</div>")
    parts.append("</div></body></html>")
    return "\n".join(parts)


def _pdf_font():
    """返回 (字体路径, 是否ttc)，供 reportlab 注册；无则 None。"""
    for p in FONT_CANDIDATES:
        if os.path.exists(p):
            return p, p.lower().endswith(".ttc")
    return None


def build_pdf(path: str, title: str, sections: list[tuple[str, str]],
              meta: dict | None = None) -> bool:
    """生成 PDF；缺 reportlab 或字体时返回 False（优雅降级）。"""
    try:
        from reportlab.lib.pagesizes import A4
        from reportlab.lib.units import mm
        from reportlab.pdfgen import canvas
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.ttfonts import TTFont
    except ImportError:
        return False
    font_info = _pdf_font()
    font_name = "Helvetica"
    if font_info:
        fp, is_ttc = font_info
        try:
            if is_ttc:
                pdfmetrics.registerFont(TTFont("CNFont", fp, subfontIndex=0))
            else:
                pdfmetrics.registerFont(TTFont("CNFont", fp))
            font_name = "CNFont"
        except Exception:
            font_name = "Helvetica"
    # 中文用注册字体；纯 Helvetica 无法渲染中文，此时不强行生成避免乱码
    has_cjk = any('\u4e00' <= ch <= '\u9fff' for ch in title + "".join(b for _, b in sections))
    if has_cjk and font_name == "Helvetica":
        return False

    c = canvas.Canvas(path, pagesize=A4)
    w, h = A4
    margin = 18 * mm
    y = h - margin
    c.setFont(font_name, 16)
    c.drawString(margin, y, title[:60])
    y -= 9 * mm
    if meta and meta.get("sub"):
        c.setFont(font_name, 9)
        c.setFillColorRGB(0.42, 0.49, 0.47)
        c.drawString(margin, y, str(meta["sub"])[:90])
        c.setFillColorRGB(0, 0, 0)
        y -= 8 * mm
    if meta and meta.get("kvs"):
        c.setFont(font_name, 9)
        for k, v in meta["kvs"][:8]:
            if y < margin + 12 * mm:
                c.showPage(); y = h - margin; c.setFont(font_name, 9)
            c.drawString(margin, y, f"{k}: {str(v)[:50]}")
            y -= 6 * mm

    def wrap_text(text, font, size, max_w):
        lines = []
        for para in str(text).split("\n"):
            cur = ""
            for ch in para:
                test = cur + ch
                if pdfmetrics.stringWidth(test, font, size) > max_w and cur:
                    lines.append(cur); cur = ch
                else:
                    cur = test
            lines.append(cur)
        return lines

    for heading, body in sections:
        if y < margin + 20 * mm:
            c.showPage(); y = h - margin
        c.setFont(font_name, 12)
        c.setFillColorRGB(0.06, 0.43, 0.34)
        c.drawString(margin, y, heading[:50])
        c.setFillColorRGB(0, 0, 0)
        y -= 7 * mm
        c.setFont(font_name, 9)
        for line in wrap_text(body, font_name, 9, w - 2 * margin):
            if y < margin:
                c.showPage(); y = h - margin; c.setFont(font_name, 9)
            c.drawString(margin, y, line)
            y -= 5 * mm
        y -= 3 * mm
    c.save()
    return True


def export_report(result: dict, out_dir: str | Path, site_name: str = "",
                  include_gb: bool = True, analysis: dict | None = None) -> dict:
    """导出中英 HTML + PDF，返回各文件路径（PDF 不可用时对应键为 None）。

    analysis：/analyze 的完整识别结果。提供时 HTML 走「结论先行 + 图表化」富报告；
    缺省时退回纯文本排版（保持旧调用兼容）。
    """
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d_%H%M%S")
    base = _safe_name(site_name or "coral_reef") + "_" + stamp
    zh = result.get("report") or result.get("reportZh") or ""
    en = result.get("reportEn") or result.get("report_en") or "报告生成失败/Report unavailable"

    kvs = []
    if result.get("priority") is not None:
        kvs.append(("修复优先级 / Priority", result.get("priority")))
    if result.get("gradeLabel"):
        kvs.append(("等级 / Grade", result["gradeLabel"]))
    if result.get("bleachRatioOfCoral") is not None:
        kvs.append(("白化占比 / Bleach ratio", f"{float(result['bleachRatioOfCoral'])*100:.1f}%"))
    meta = {"sub": f"GB/T 45025-2024 · {stamp}", "kvs": kvs}

    sections_zh = [("珊瑚礁生态评估报告", zh)]
    sections_en = [("Coral Reef Conservation Assessment", en)]
    gb = result.get("gbAssessment")
    if include_gb and gb:
        # PDF 版本用「人话」摘要，不再塞原始 JSON
        tla = ((gb.get("threeLevelAssessment") or {}).get("levels") or {}).get("indicator") or {}
        rp = gb.get("restorationPriority") or {}
        lines = []
        if tla.get("items"):
            lines.append(f"可评估指标 {tla.get('assessableCount')}/{tla.get('totalCount')}，"
                         f"综合恢复率 {tla.get('overallRecoveryRate')}")
            for it in tla["items"]:
                tag = "AI可算" if it.get("assessable") else "须人工调查"
                lines.append(f"  · [{tag}] {it.get('zh')}: 现值 {it.get('value')}{it.get('unit') or ''}"
                             f" / 目标 {it.get('target')} / 恢复率 {it.get('recoveryRate') or '—'}")
        if rp.get("label"):
            lines.append(f"修复优先级：{rp.get('label')}（{rp.get('score')} 分）")
            for r in (rp.get("reasons") or [])[:3]:
                lines.append(f"  · {r}")
        body = "\n".join(lines) or json.dumps(gb.get("threeLevelAssessment", {}), ensure_ascii=False, indent=1)
        sections_zh.append(("国标研判（GB/T 45025-2024）", body))
        sections_en.append(("GB/T 45025-2024 Assessment", body))

    paths = {}
    for lang, title, sections in [
        ("zh", "珊瑚礁生态评估报告", sections_zh),
        ("en", "Coral Reef Conservation Assessment Report", sections_en),
    ]:
        hp = out / f"{base}_{lang}.html"
        if analysis:
            hp.write_text(_rich_html(result, analysis, "zh" if lang == "zh" else "en",
                                     title, meta), encoding="utf-8")
        else:
            hp.write_text(build_html(title, "zh-CN" if lang == "zh" else "en",
                                     sections, meta), encoding="utf-8")
        paths[f"html_{lang}"] = str(hp)
        pp = out / f"{base}_{lang}.pdf"
        ok = build_pdf(str(pp), title, sections, meta)
        paths[f"pdf_{lang}"] = str(pp) if ok else None
    return paths


if __name__ == "__main__":
    # 自测：给一份最小结果，导出到临时目录
    import tempfile
    r = {"report": "测试中文报告：活珊瑚覆盖率 35%，白化率 20%。",
         "reportEn": "Test EN report: coral cover 35%, bleaching 20%.",
         "priority": 68, "gradeLabel": "中优先"}
    out = tempfile.mkdtemp(prefix="coral_report_")
    print(export_report(r, out, "自测礁区"))


def build_report_from_analysis(a: dict) -> dict:
    """从 /analyze 结果组装中英报告。

    场景：用户只上传照片、没填坐标，后端不会生成 restoration.report。
    此时报告仍应可用 —— 用识别结果 + 国标研判拼出一份完整报告，
    气候维度缺失时如实标注"未提供坐标"。
    """
    if not isinstance(a, dict):
        a = {}
    cover = a.get("cover") or {}
    bl = a.get("bleaching") or {}
    cr = a.get("coralRegion") or {}
    cl = a.get("climate") or {}
    gb = a.get("gbAssessment") or {}
    rest = a.get("restoration") or {}

    def pf(v):
        try:
            return f"{float(v) * 100:.2f}%"
        except Exception:
            return "—"

    genera = [str(g.get("genus")) for g in (cr.get("top") or []) if g.get("genus")][:5]
    cons = (bl.get("consensus") or {})
    prio = gb.get("restorationPriority") or {}
    cstress = gb.get("climateResilience") or {}
    tla = ((gb.get("threeLevelAssessment") or {}).get("levels") or {}).get("indicator") or {}

    zh = [
        "【珊瑚礁生态评估报告】", "",
        "一、影像识别结果",
        f"    活造礁珊瑚覆盖率：{pf(cover.get('alivePct'))}",
        f"    白化珊瑚占比    ：{pf(cover.get('bleachedPct'))}（占珊瑚总量 {pf(cover.get('bleachingShareOfCoral'))}）",
        f"    死亡珊瑚占比    ：{pf(cover.get('deadPct'))}",
        f"    藻类覆盖        ：{pf(cover.get('algaePct'))}",
        f"    珊瑚总覆盖      ：{pf(cover.get('coralTotalPct'))}",
        f"    白化判别        ：{bl.get('labelCn') or '—'}（置信度 {bl.get('confidence') if bl.get('confidence') is not None else '—'}）",
        f"    采用模型        ：{bl.get('model') or '—'}",
    ]
    if cons.get("reason"):
        zh.append(f"    双模型共识      ：{cons.get('reason')}")
    zh.append(f"    主要珊瑚属      ：{'、'.join(genera) if genera else '未识别'}")

    zh += ["", "二、国标 GB/T 45025-2024 研判"]
    if gb.get("ok"):
        zh.append(f"    {'；'.join([s.get('zh', '') for s in (gb.get('workflow', {}).get('steps') or [])][:6])}")
        if tla.get("items"):
            zh.append(f"    指标级可评估项：{tla.get('assessableCount')}/{tla.get('totalCount')}"
                      f"，综合恢复率 {tla.get('overallRecoveryRate')}")
            for it in tla["items"][:8]:
                if it.get("assessable"):
                    zh.append(f"      · {it.get('zh')}：现值 {it.get('value')}{it.get('unit') or ''}"
                              f"，目标 {it.get('target')}，恢复率 {it.get('recoveryRate')}，{it.get('grade')}")
        if prio.get("label"):
            zh.append(f"    修复优先级      ：{prio.get('label')}（{prio.get('score')} 分）")
            for r in (prio.get("reasons") or [])[:3]:
                zh.append(f"      · {r}")
    else:
        zh.append("    本次未生成国标研判（需图像识别结果）。")

    zh += ["", "三、气候韧性（NOAA CRW）"]
    if cl.get("ok"):
        zh += [f"    评估年份：{cl.get('year')}；DHW 峰值 {cl.get('dhwMax')}；预警等级 {cl.get('baaLabel')}",
               f"    DHW≥4 天数：{cl.get('daysDhwGe4')}；DHW≥8 天数：{cl.get('daysDhwGe8')}",
               f"    解读：{cl.get('verdict') or '—'}"]
    elif cstress.get("available"):
        zh += [f"    胁迫评分 {cstress.get('stressScore')}（{cstress.get('stressLevel')}）",
               f"    恢复潜力 {cstress.get('recoveryPotential')}；{cstress.get('note') or ''}"]
    else:
        zh.append("    未提供坐标，气候韧性维度未纳入（不影响图像识别与国标指标）。")

    if rest.get("reasoning"):
        zh += ["", "四、研判结论", f"    {rest.get('reasoning')}"]
        for x in (rest.get("actions") or [])[:3]:
            zh.append(f"    · {x}")

    zh += ["", "五、声明",
           "    AI 识别仅代替人眼读图；站位布设、多时相监测、病害与补充量调查、",
           "    三级效果评估与等级判定仍须由专业人员按 GB/T 45025-2024 逐步完成。",
           "    本报告为决策支持，非国标认证结论。"]

    en = [
        "[Coral Reef Assessment Report]", "",
        "I. Image-based results",
        f"    Live reef-building coral cover: {pf(cover.get('alivePct'))}",
        f"    Bleached coral               : {pf(cover.get('bleachedPct'))}",
        f"    Dead coral                   : {pf(cover.get('deadPct'))}",
        f"    Macroalgae cover             : {pf(cover.get('algaePct'))}",
        f"    Total coral cover            : {pf(cover.get('coralTotalPct'))}",
        f"    Bleaching classification     : {bl.get('label') or '—'} (confidence {bl.get('confidence') if bl.get('confidence') is not None else '—'})",
        f"    Model                        : {bl.get('model') or '—'}",
        f"    Dominant genera              : {', '.join(genera) if genera else 'not identified'}",
        "", "II. GB/T 45025-2024 assessment",
    ]
    if gb.get("ok"):
        if tla.get("items"):
            en.append(f"    Indicator-level assessable: {tla.get('assessableCount')}/{tla.get('totalCount')}"
                      f"; overall recovery rate {tla.get('overallRecoveryRate')}")
        if prio.get("label"):
            en.append(f"    Restoration priority: {prio.get('label')} (score {prio.get('score')})")
    else:
        en.append("    Not generated (image results required).")

    en += ["", "III. Climate resilience (NOAA CRW)"]
    if cl.get("ok"):
        en.append(f"    Year {cl.get('year')}; DHW peak {cl.get('dhwMax')}; alert {cl.get('baaLabel')}")
    elif cstress.get("available"):
        en.append(f"    Stress score {cstress.get('stressScore')} ({cstress.get('stressLevel')})")
    else:
        en.append("    Coordinates not provided; climate dimension omitted.")

    en += ["", "IV. Statement",
           "    AI only replaces human visual reading; station design, multi-temporal monitoring,",
           "    disease/recruitment surveys and grade determination must follow GB/T 45025-2024.",
           "    Decision support only, not a certified conclusion."]

    return {
        "report": "\n".join(zh),
        "reportEn": "\n".join(en),
        "gbAssessment": gb,
        "priority": prio.get("score"),
        "gradeLabel": prio.get("label"),
        "bleachRatioOfCoral": cover.get("bleachingShareOfCoral"),
    }
