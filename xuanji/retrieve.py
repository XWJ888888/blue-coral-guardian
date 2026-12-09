#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""玄玑 · 领域知识检索：BM25 + 结构化直查（年份/物种/国标）。

零外部依赖、离线可跑；每次回答都带 source 与 doc id，供溯源与反馈。
"""
from __future__ import annotations

import json
import math
import re
from collections import Counter

from . import config as C

_CACHE: dict | None = None

# 领域同义词：把用户口语/俗称映射到知识库正式术语，显著提升召回（迭代时在这里加）
SYNONYMS = {
    "棘冠海星": "长棘海星", "魔鬼海星": "长棘海星", "crownofthorns": "长棘海星",
    "acanthaster": "长棘海星", "海盘车": "海星",
    "度数周": "dhw", "热应激累积": "dhw", "degreeheatingweeks": "dhw",
    "白化预警": "baa", "白化警报": "baa", "bleachingalert": "baa",
    "珊瑚白化": "白化", "热压力": "dhw", "热应力": "dhw",
    "国标": "gbt45025", "修复指南": "gbt45025",
    "鹿角珊瑚": "acropora", "滨珊瑚": "porites", "脑珊瑚": "porites",
}


def _expand(q: str) -> str:
    """同义词扩展：只增不减，避免用户口语与库内正式术语对不上。"""
    low = q.lower()
    extra = []
    for a, b in SYNONYMS.items():
        if a in low and b not in low:
            extra.append(b)
        if b in low and a not in low:
            extra.append(a)
    return q + " " + " ".join(extra)


def _tok(s: str) -> list[str]:
    """中文按单字+二元组，英文/数字按词；保留年份与学名。"""
    s = (s or "").lower()
    zh = re.findall(r"[\u4e00-\u9fa5]", s)
    out = zh + ["".join(zh[i:i + 2]) for i in range(len(zh) - 1)]
    out += re.findall(r"[a-z]{2,}|\d{4}", s)
    return out


def _load() -> tuple[list[dict], list[Counter], Counter, int, float]:
    global _CACHE
    if _CACHE is not None:
        return _CACHE
    if not C.KB_PATH.exists():
        _CACHE = ([], [], Counter(), 1, 1.0)
        return _CACHE
    docs = json.loads(C.KB_PATH.read_text(encoding="utf-8"))
    tks, df = [], Counter()
    for d in docs:
        t = _tok(d.get("title", "") * 2 + " " + d.get("text", "") + " " + " ".join(d.get("tags") or []))
        c = Counter(t)
        tks.append(c)
        df.update(c.keys())
    n = max(len(docs), 1)
    avg = sum(sum(c.values()) for c in tks) / n if tks else 1.0
    _CACHE = (docs, tks, df, n, max(avg, 1.0))
    return _CACHE


def invalidate():
    global _CACHE
    _CACHE = None


_YEAR = re.compile(r"(19[89]\d|20[0-4]\d)\s*年?")
_LATLON = re.compile(r"([\d.]+)\s*[,，Nn]\s*([\d.]+)")


def structured(query: str) -> list[dict]:
    """确定性直查：年份问题 / 坐标问题 → 调真实 NOAA 档案，不经 BM25 猜测。"""
    hits: list[dict] = []
    years = [int(y) for y in _YEAR.findall(query or "")]
    if years:
        try:
            import sys
            # 本地 CODE/scripts/；服务器 /www/blue-san/scripts/（两条都试）
            for _p in (C.CODE_ROOT / "scripts", C.SERVER_ROOT / "scripts"):
                if str(_p) not in sys.path:
                    sys.path.insert(0, str(_p))
            import noaa_live as NL
            la, lo = 16.834, 112.338  # 西沙默认参考点（与档案 bbox 一致）
            m = _LATLON.search(query)
            if m:
                la, lo = float(m.group(1)), float(m.group(2))
            for y in years[:3]:
                r = NL.archive_year(la, lo, y)
                if not r:
                    continue
                text = (f"{y} 年坐标 ({la},{lo}) 的 NOAA CRW 热压力档案：DHW 峰值 {r['dhwMax']}，"
                        f"BAA {r['baa']}（{r['baaLabel']}），DHW≥4 天数 {r['daysDhwGe4']}，"
                        f"≥8 天数 {r['daysDhwGe8']}，峰值日 {r['peakDate']}，"
                        f"HotSpot {r.get('hotspotMax')}。来源：{r['baaSource']}。")
                hits.append({"id": f"noaa-live:{y}", "title": f"{y} 年 NOAA 档案直查", "text": text,
                             "source": "NOAA CRW 42 年档案（实时直查）", "score": 1.0,
                             "tags": ["NOAA", str(y)], "meta": {"year": y, "lat": la, "lon": lo}})
        except Exception:
            pass
    return hits


def search(query: str, k: int | None = None, kinds: list[str] | None = None) -> list[dict]:
    k = k or C.TOP_K
    direct = structured(query)
    docs, tks, df, n, avg = _load()
    if not docs:
        return direct
    q = Counter(_tok(_expand(query)))
    scored = []
    for i, d in enumerate(docs):
        if kinds and d.get("kind") not in kinds:
            continue
        c = tks[i]
        s = 0.0
        for t, tfq in q.items():
            if t not in c:
                continue
            idf = math.log(1 + (n - df[t] + 0.5) / (df[t] + 0.5))
            tf = c[t]
            s += idf * (tf * 2.2) / (tf + 1.2 * (0.25 + 0.75 * sum(c.values()) / avg)) * min(tfq, 2)
        # 标题命中加成：标题是人工审校过的主题，优先于正文碰巧出现的词
        title = d.get("title", "").lower()
        ts = set(_tok(_expand(title)))
        s *= 1.0 + 0.25 * len(set(q) & ts) / max(len(set(q)), 1)
        if s > 0:
            scored.append((s, d))
    scored.sort(key=lambda x: -x[0])
    top = scored[:max(k * 2, k)]
    mx = top[0][0] if top else 1.0
    out = []
    for s, d in top:
        out.append({"id": d["id"], "title": d["title"], "text": d["text"],
                    "source": d["source"], "score": round(s / mx, 3),
                    "tags": d.get("tags", []), "meta": d.get("meta", {}), "kind": d["kind"]})
    # 结构化直查置顶，其余去重
    seen = {h["id"] for h in direct}
    merged = direct + [h for h in out if h["id"] not in seen and h["score"] >= C.MIN_SCORE]
    return merged[:k]


def by_id(doc_id: str) -> dict | None:
    """按依据 ID 精确取原文，用于结论溯源（cited basis → source 链闭合）。"""
    if not doc_id:
        return None
    for h in structured(doc_id):
        if h["id"] == doc_id:
            return h
    docs, _, _, _, _ = _load()
    for d in docs:
        if d["id"] == doc_id:
            return {"id": d["id"], "title": d["title"], "text": d["text"],
                    "source": d["source"], "score": 1.0,
                    "tags": d.get("tags", []), "meta": d.get("meta", {}), "kind": d["kind"]}
    return None


if __name__ == "__main__":
    import sys
    for q in sys.argv[1:] or ["西沙 1998 年热压力如何？", "鹿角珊瑚 白化风险", "GB/T 45025 白化率口径"]:
        print("Q:", q)
        for h in search(q, 3):
            print("  ", round(h["score"], 3), h["id"], h["title"][:40], "|", h["source"])
