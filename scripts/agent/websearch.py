#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""agent.websearch —— 轻量联网检索（Bing 网页版），给 AI 问答补充最新/库外知识。

用法（无外部依赖，requests 即可）：
    from agent import websearch
    hits = websearch.search("珊瑚白化分级 标准", k=5)
    # [{title, url, snippet}]

设计约定：
  · 只做「检索 + 摘录」，不做正文抓取（保持毫秒~秒级，不拖慢对话）；
  · 所有条目必带 url，供前端渲染成可点击来源卡（像豆包一样可溯源）；
  · 网络不可用 / 解析失败一律返回 []，上层照旧走知识库回答，不阻断。
"""
from __future__ import annotations

import re
import time
from typing import Any

_UA = ("Mozilla/5.0 (Windows NT 10.0) AppleWebKit/537.36 "
       "(KHTML, like Gecko) Chrome/120 Safari/537.36")

_CACHE: dict[str, tuple[float, list[dict]]] = {}
_CACHE_TTL = 1800  # 半小时内的相同查询直接复用


def _strip_tags(html: str) -> str:
    html = re.sub(r"<[^>]+>", "", html)
    return re.sub(r"\s+", " ", html).strip()


def _parse_sogou(html: str, k: int) -> list[dict]:
    """搜狗 SERP：结果质量最好（新闻/知乎/政府站都有），链接为搜狗中转（点击自动 302 到原文）。"""
    out: list[dict] = []
    # h3.vr-title → a[href] 标题
    titles = re.findall(
        r'<h3 class="vr-title[^"]*">\s*<a[^>]*href="([^"]+)"[^>]*>(.*?)</a>',
        html, re.S)
    for url, t_html in titles:
        title = _strip_tags(t_html)
        if not title:
            continue
        if url.startswith("/link?"):
            url = "https://www.sogou.com" + url
        # 摘要：标题位置向后截一段，取首个 <p>/<div class=...> 文本
        pos = html.find(t_html)
        seg = html[pos:pos + 1500] if pos > 0 else ""
        m_s = re.search(r'<(?:p|div)[^>]*class="[^"]*(?:text-layout|str-text-info|fz-mid space-txt)[^"]*"[^>]*>(.*?)</(?:p|div)>', seg, re.S)
        snippet = _strip_tags(m_s.group(1))[:220] if m_s else ""
        out.append({"title": title[:80], "url": url, "snippet": snippet})
        if len(out) >= k:
            break
    return out


def _parse_360(html: str, k: int) -> list[dict]:
    """360 搜索 SERP（so.com）：备用引擎。"""
    out: list[dict] = []
    titles = re.findall(
        r'<h3 class="res-title[^"]*">\s*<a[^>]*href="(http[^"]+)"[^>]*>(.*?)</a>',
        html, re.S)
    for url, t_html in titles:
        title = _strip_tags(t_html)
        if not title:
            continue
        pos = html.find(t_html)
        seg = html[pos:pos + 1500] if pos > 0 else ""
        m_s = re.search(r'<p[^>]*class="res-desc[^"]*"[^>]*>(.*?)</p>', seg, re.S)
        snippet = _strip_tags(m_s.group(1))[:220] if m_s else ""
        out.append({"title": title[:80], "url": url, "snippet": snippet})
        if len(out) >= k:
            break
    return out


def _parse_bing(html: str, k: int) -> list[dict]:
    """Bing SERP（兜底：cn.bing 对程序化请求可能返回泛百科降级页，结果仅供兜底）。"""
    out: list[dict] = []
    blocks = re.findall(r'<li class="b_algo".*?</li>', html, re.S)
    for b in blocks:
        m_url = re.search(r'<a[^>]+href="(http[^"]+)"', b)
        if not m_url:
            continue
        url = m_url.group(1)
        m_t = re.search(r'<h2[^>]*>(.*?)</h2>', b, re.S)
        title = _strip_tags(m_t.group(1)) if m_t else ""
        m_s = re.search(r'<p[^>]*>(.*?)</p>', b, re.S)
        snippet = _strip_tags(m_s.group(1))[:220] if m_s else ""
        if title and url.startswith("http"):
            out.append({"title": title[:80], "url": url, "snippet": snippet})
        if len(out) >= k:
            break
    return out


def _fetch(url: str, params: dict, timeout: float) -> str | None:
    try:
        import requests as _rq
        s = _rq.Session()
        s.headers.update({"User-Agent": _UA, "Accept-Language": "zh-CN,zh;q=0.9"})
        r = s.get(url, params=params, timeout=timeout, allow_redirects=True)
        if r.status_code == 200 and len(r.text) > 5000:
            return r.text
    except Exception:
        pass
    return None


def search(query: str, k: int = 5, timeout: float = 5.0) -> list[dict]:
    """多引擎网页检索：搜狗/360/Bing **并行竞速**（谁先返回有效结果用谁），
    最坏耗时 ≈ 单引擎超时（约 5s），不再串行叠加。任何失败返回 []。"""
    q = (query or "").strip()
    if not q:
        return []
    ck = q[:80]
    hit = _CACHE.get(ck)
    if hit and time.time() - hit[0] < _CACHE_TTL:
        return hit[1][:k]

    engines = [  # (优先级, URL, 参数, 解析器)：优先级小者胜（同为有效结果时）
        (0, "https://www.sogou.com/web", {"query": q}, _parse_sogou),
        (1, "https://www.so.com/s", {"q": q}, _parse_360),
        (2, "https://www.bing.com/search", {"q": q, "setmkt": "zh-CN"}, _parse_bing),
    ]
    results: list[tuple[int, list[dict]]] = []
    try:
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=3) as ex:
            futs = [ex.submit(_fetch, url, params, timeout) for _, url, params, _ in engines]
            for (prio, _, _, parser), fut in zip(engines, futs):
                try:
                    html = fut.result(timeout=timeout + 1.5)
                except Exception:
                    continue
                if html:
                    hits = parser(html, k)
                    if hits:
                        results.append((prio, hits))
    except Exception:
        pass

    # 取质量最好（优先级最高）的引擎结果；并行竞速下延迟已被最长引擎封顶
    hits: list[dict] = []
    if results:
        results.sort(key=lambda x: x[0])
        hits = results[0][1]
    # 相关性校验：反爬降级 SERP 会返回"某字_汉语字典"类无关结果，宁缺毋滥
    hits = _filter_relevant(hits, q)
    _CACHE[ck] = (time.time(), hits)
    return hits[:k]


def _tokens(q: str) -> set[str]:
    """查询 token 化：英文/数字词 + 中文二元组（用于相关性校验）。"""
    q = (q or "").lower()
    en = set(re.findall(r"[a-z0-9]{2,}", q))
    zh = re.findall(r"[\u4e00-\u9fa5]", q)
    stop = set("的了和与及或在对为是有不个我你他这那及其之以于而从被将把等一二三四五吗怎么如何")
    zh2 = {"".join(zh[i:i + 2]) for i in range(len(zh) - 1)} - stop
    return en | zh2


def _filter_relevant(hits: list[dict], query: str, min_overlap: int = 2) -> list[dict]:
    """丢弃与查询无关的降级结果（如反爬 SERP 返回的'某字_汉语字典'泛页）。
    搜索引擎对程序化请求常返回不相关降级页，宁缺毋滥。"""
    qt = _tokens(query)
    if not qt:
        return hits
    out = []
    for h in hits:
        ht = _tokens(h.get("title") or "") | _tokens(h.get("snippet") or "")
        if len(qt & ht) >= min_overlap:
            out.append(h)
    return out


def format_sources_block(hits: list[dict], max_n: int = 4) -> str:
    """把检索结果格式化成带来源的回答片段（纯文本版本）。"""
    if not hits:
        return ""
    lines = ["我从网上查到了这些资料："]
    for i, h in enumerate(hits[:max_n], 1):
        t = h.get("title") or h.get("url") or ""
        sn = (h.get("snippet") or "").strip()
        line = f"{i}. {t}"
        if sn:
            line += f" —— {sn[:120]}"
        line += f"\n   来源：{h.get('url','')}"
        lines.append(line)
    return "\n".join(lines)
