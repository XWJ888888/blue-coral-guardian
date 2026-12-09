#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""玄玑 · 知识底座构建器
把项目已有的全部真实数据统一成一份可检索知识库 kb.json + manifest.json。
只读现有数据库/文件，不造数据；任何来源缺失就跳过并在 manifest 里标注。
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from datetime import datetime, timezone

from . import config as C


def _sha(p) -> str:
    try:
        h = hashlib.sha256()
        with open(p, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        return h.hexdigest()[:16]
    except Exception:
        return ""


def _doc(id_: str, kind: str, title: str, text: str, source: str,
         tags: list[str] | None = None, meta: dict | None = None) -> dict:
    text = str(text or "").strip()
    # 剔除报告里"待办/构建中"这类过期表述，避免被当成现状引用
    for phrase in C.STALE_PHRASES:
        text = re.sub(r"[^\n。；]{0,60}" + re.escape(phrase) + r"[^\n。；]{0,60}", "", text)
    return {"id": id_, "kind": kind, "title": title, "text": text.strip(),
            "source": source, "tags": tags or [], "meta": meta or {}}


def _from_corals(docs: list[dict]) -> int:
    p = C.SOURCES["corals_db"]
    if not p.exists():
        return 0
    n = 0
    con = sqlite3.connect(str(p))
    try:
        for row in con.execute("SELECT id,name,latin,genus,genusCn,family,level,`group`,desc,dist,bleachingRisk,reefBuilding FROM corals"):
            cid, name, latin, genus, genus_cn, family, level, group_, desc, dist, risk, reef = row
            parts = [f"中文名：{name or ''}", f"学名：{latin or ''}"]
            if genus_cn or genus:
                parts.append(f"属：{genus_cn or genus}")
            if family:
                parts.append(f"科：{family}")
            if group_:
                parts.append(f"类群：{group_}")
            if reef:
                parts.append(f"造礁性：{reef}")
            if risk:
                parts.append(f"白化风险：{risk}")
            if desc:
                parts.append(f"形态与识别：{desc}")
            if dist:
                parts.append(f"分布：{dist}")
            tags = [x for x in (name, latin, genus_cn, genus, family, level, group_) if x]
            docs.append(_doc(f"coral:{cid}", "coral", f"{name or latin or '未命名'}（{latin or ''}）",
                             "；".join(parts), "珊瑚图鉴库", tags,
                             {"latin": latin, "genus": genus, "family": family, "risk": risk}))
            n += 1
    finally:
        con.close()
    return n


def _from_fauna(docs: list[dict]) -> int:
    p = C.SOURCES["fauna_db"]
    if not p.exists():
        return 0
    n = 0
    con = sqlite3.connect(str(p))
    try:
        for row in con.execute("SELECT id,name,latin,genus,family,`group`,trait,desc,diet,habit,dist,danger,care FROM fauna"):
            fid, name, latin, genus, family, group_, trait, desc, diet, habit, dist, danger, care = row
            parts = [f"中文名：{name or ''}", f"学名：{latin or ''}"]
            for k, v in (("类群", group_), ("科", family), ("属", genus), ("生态性状", trait),
                         ("食性", diet), ("习性", habit), ("分布", dist), ("危险性", danger),
                         ("保育提示", care), ("介绍", desc)):
                if v:
                    parts.append(f"{k}：{v}")
            tags = [x for x in (name, latin, genus, family, group_, trait) if x]
            docs.append(_doc(f"fauna:{fid}", "fauna", f"{name or latin or '未命名'}（{latin or ''}）",
                             "；".join(parts), "礁栖生物图鉴库", tags,
                             {"latin": latin, "group": group_, "danger": danger}))
            n += 1
    finally:
        con.close()
    return n


def _from_kb(docs: list[dict]) -> int:
    p = C.SOURCES["agent_kb"]
    if not p.exists():
        return 0
    try:
        items = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return 0
    n = 0
    for it in items if isinstance(items, list) else []:
        if not isinstance(it, dict):
            continue
        docs.append(_doc(f"kb:{it.get('id', n)}", "standard", it.get("title") or it.get("section") or "",
                         it.get("text") or it.get("content") or "", it.get("doc") or "领域知识库",
                         list(it.get("tags") or []), {"section": it.get("section")}))
        n += 1
    return n


def _from_noaa(docs: list[dict]) -> int:
    """42 年档案不逐格点入库，按「年 × 区域」聚合，给 LLM 可引用的事实句。"""
    p = C.SOURCES["noaa_archive"]
    if not p.exists():
        return 0
    try:
        obj = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return 0
    years = obj.get("years") or {}
    regions = obj.get("regions") or {}
    n = 0
    docs.append(_doc("noaa:coverage", "climate", "NOAA CRW 热压力档案覆盖范围",
                     f"本地 NOAA CRW 官方档案覆盖 {min(years, default='')}–{max(years, default='')} 共 {len(years)} 个年份；"
                     f"区域：{', '.join(regions.keys())}；变量：{', '.join((obj.get('variables') or [])[:8])}。"
                     f"主档案 region={obj.get('region')}。BAA 口径：{obj.get('baaSource') or 'NOAA 官方'}。",
                     "NOAA CRW 官方档案", ["NOAA", "CRW", "42年", "1985", "2026", "DHW", "BAA", "热压力"],
                     {"years": sorted(years, key=int), "nYears": len(years)}))
    n += 1
    # 每年一条摘要（取全区域最高 DHW 格点做代表，明确标注为区域峰值）
    for yr, cells in sorted(years.items(), key=lambda kv: str(kv[0])):
        if not isinstance(cells, dict):
            continue
        best = None
        for key, c in cells.items():
            if not isinstance(c, dict):
                continue
            if best is None or float(c.get("max") or 0) > float(best.get("max") or 0):
                best = c
        if not best:
            continue
        text = (f"{yr} 年 NOAA CRW 热压力：档案区域 DHW 峰值 {best.get('max')} ℃·周，"
                f"≥4 的天数 {best.get('ge4')} 天，≥8 的天数 {best.get('ge8')} 天，"
                f"HotSpot 峰值 {best.get('hotspotMax')}，BAA 等级 {best.get('baa')}（{best.get('baaLabel') or ''}），"
                f"SST 峰值 {best.get('sstMax')}℃，峰值日期 {best.get('peak')}。"
                f"逐年完整逐格点数据见 climate_index.json，可用 /climate?lat=&lon=&year={yr} 查询指定坐标。")
        docs.append(_doc(f"noaa:year:{yr}", "climate", f"{yr} 年 NOAA 热压力（区域峰值）", text,
                         "NOAA CRW 官方档案", ["NOAA", str(yr), "DHW", "BAA", "热压力", "白化"],
                         {"year": int(yr), "dhwMax": best.get("max"), "baa": best.get("baa")}))
        n += 1
    return n


def _from_markdown(docs: list[dict]) -> int:
    """技术报告/闭环文档按二级标题切段，避免整篇塞爆上下文。"""
    n = 0
    for key, path in (("tech_report", C.SOURCES["tech_report"]), ("closure_doc", C.SOURCES["closure_doc"])):
        if not path.exists():
            continue
        try:
            txt = path.read_text(encoding="utf-8")
        except Exception:
            continue
        chunks = re.split(r"\n(?=#{1,3}\s)", txt)
        for i, ch in enumerate(chunks):
            ch = ch.strip()
            if len(ch) < 30:
                continue
            title = next((ln.lstrip("# ").strip() for ln in ch.splitlines() if ln.startswith("#")), path.stem)
            docs.append(_doc(f"doc:{key}:{i}", "doc", title[:120], ch[:4000],
                             path.name, ["技术报告", "架构", "蓝珊"] if key == "tech_report" else ["闭环", "监测"],
                             {"file": path.name}))
            n += 1
    return n


def _from_prior(docs: list[dict]) -> int:
    p = C.SOURCES["species_prior"]
    if not p.exists():
        return 0
    try:
        obj = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return 0
    txt = json.dumps(obj, ensure_ascii=False)
    docs.append(_doc("prior:regions", "prior", "地理先验：8 大礁域优势种",
                     "本项目按 GPS/点位把海域划入 8 大礁域，域内优势种加权、域外降权。"
                     "地理先验只调整排序，不改变识别证据本身。" + txt[:3500],
                     "species_prior.json", ["地理先验", "礁域", "优势种"]))
    return 1


def _from_metrics(docs: list[dict]) -> int:
    p = C.SOURCES["metrics"]
    if not p.exists():
        return 0
    try:
        obj = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return 0
    docs.append(_doc("metrics:latest", "metric", "模型评测指标快照",
                     "以下为本项目真实评测指标快照（口径见原文）：" + json.dumps(obj, ensure_ascii=False)[:2200],
                     "metrics.json", ["指标", "评测", "准确率"]))
    return 1


def _from_monitor(docs: list[dict]) -> int:
    p = C.SOURCES["monitor_db"]
    if not p.exists():
        return 0
    n = 0
    try:
        con = sqlite3.connect(str(p))
        for row in con.execute("SELECT kind, species, lat, lon, ts FROM events ORDER BY ts DESC LIMIT 300"):
            kind, species, lat, lon, ts = row
            docs.append(_doc(f"monitor:{ts}:{n}", "monitor", f"监测事件 {kind} {species or ''}",
                             f"{ts} 于 ({lat},{lon}) 记录 {kind} 事件，物种/对象：{species or '未标注'}。"
                             "数据来自用户照片回流与自动上报，待人工复核。",
                             "monitor.db", ["监测", "回流", str(kind)]))
            n += 1
        con.close()
    except Exception:
        return 0
    return n


def build(verbose: bool = True) -> dict:
    C.ensure_dirs()
    docs: list[dict] = []
    counts = {
        "coral": _from_corals(docs),
        "fauna": _from_fauna(docs),
        "standard": _from_kb(docs),
        "climate": _from_noaa(docs),
        "doc": _from_markdown(docs),
        "prior": _from_prior(docs),
        "metric": _from_metrics(docs),
        "monitor": _from_monitor(docs),
    }
    manifest = {
        "version": C.VERSION,
        "model": C.MODEL_NAME,
        "builtAt": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
        "docCount": len(docs),
        "counts": counts,
        "sources": {k: {"path": str(v), "exists": v.exists(), "sha256": _sha(v) if v.exists() else ""}
                    for k, v in C.SOURCES.items()},
        "config": {"topK": C.TOP_K, "minScore": C.MIN_SCORE, "backend": C.BACKEND},
    }
    C.KB_PATH.write_text(json.dumps(docs, ensure_ascii=False), encoding="utf-8")
    C.MANIFEST_PATH.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    if verbose:
        print(f"[玄玑] 索引已构建：{len(docs)} 条 → {C.KB_PATH}")
        print(f"[玄玑] 来源分布：{counts}")
    return manifest


if __name__ == "__main__":
    build()
