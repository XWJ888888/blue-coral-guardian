#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""玄玑 · 领域评测集与评测器。

每次迭代（改提示词/加知识/换后端）跑一遍，输出可比较的指标：
  - 检索命中率：期望文档 id/来源是否进入 top-k
  - 答案关键词覆盖率：期望出现的术语是否出现
  - 拒答正确率：无证据问题是否如实说明不足
  - 平均时延
评测集可增补：直接往 evalset.json 追加 {"q","expect_source"|"expect_id","keywords","should_refuse"}
"""
from __future__ import annotations

import json
import time

from . import config as C
from . import engine, retrieve

DEFAULT_EVALSET = [
    {"q": "西沙 1998 年热压力如何？", "expect_id": "noaa-live:1998", "keywords": ["1998", "DHW", "BAA"]},
    {"q": "2024 年 NOAA 白化警报等级是什么？", "expect_id": "noaa-live:2024", "keywords": ["2024", "BAA"]},
    {"q": "GB/T 45025-2024 白化率和死亡率怎么统计？", "expect_source": "GB/T 45025-2024", "keywords": ["白化率", "死亡率"]},
    {"q": "珊瑚礁修复效果分几级？", "expect_source": "GB/T 45025-2024", "keywords": ["优", "良", "中", "差"]},
    {"q": "鹿角珊瑚属的白化风险怎样？", "expect_kind": "coral", "keywords": ["鹿角", "Acropora"]},
    {"q": "长棘海星是珊瑚的天敌吗？有什么危害？", "expect_kind": "fauna", "keywords": ["长棘海星", "珊瑚"]},
    {"q": "NOAA 的 DHW 是什么含义？", "keywords": ["DHW", "热压力"]},
    {"q": "蓝珊的珊瑚图鉴收录了多少种？", "keywords": ["种"]},
]


def load_evalset() -> list[dict]:
    if C.EVAL_PATH.exists():
        try:
            d = json.loads(C.EVAL_PATH.read_text(encoding="utf-8"))
            if isinstance(d, list) and d:
                return d
        except Exception:
            pass
    return DEFAULT_EVALSET


def run(verbose: bool = True) -> dict:
    retrieve.invalidate()
    cases = load_evalset()
    n = len(cases)
    hit = kw_ok = refuse_ok = 0
    lat = 0.0
    rows = []
    for c in cases:
        r = engine.ask(c["q"], top_k=C.TOP_K)
        hits = r.get("sources") or []
        ans = r.get("answer") or ""
        lat += r.get("latencyMs", 0)
        h_ok = True
        if c.get("expect_id"):
            h_ok = any(x["id"] == c["expect_id"] for x in hits)
        elif c.get("expect_source"):
            h_ok = any(c["expect_source"] in x["source"] for x in hits)
        elif c.get("expect_kind"):
            h_ok = any(x["kind"] == c["expect_kind"] for x in hits)
        if c.get("expect_id") or c.get("expect_source") or c.get("expect_kind"):
            hit += int(h_ok)
        kws = c.get("keywords") or []
        k_hit = sum(1 for w in kws if w in ans)
        k_ok = (k_hit / len(kws)) >= 0.5 if kws else True
        kw_ok += int(k_ok)
        r_ok = True
        if c.get("should_refuse"):
            r_ok = ("不足以" in ans or "没有可靠" in ans or "不明确" in ans)
            refuse_ok += int(r_ok)
        rows.append({"q": c["q"], "hit": h_ok, "kw": f"{k_hit}/{len(kws)}",
                     "refuse": r_ok if c.get("should_refuse") else "-",
                     "backend": r.get("backend"), "ms": r.get("latencyMs")})
        if verbose:
            print(f"[{'OK' if h_ok and k_ok else '..'}] {c['q'][:34]:<36} 命中={h_ok} 词={k_hit}/{len(kws)} "
                  f"后端={r.get('backend')} {r.get('latencyMs')}ms")
    n_ref = sum(1 for c in cases if c.get("should_refuse"))
    n_eval = sum(1 for c in cases if c.get("expect_id") or c.get("expect_source") or c.get("expect_kind"))
    summary = {
        "version": C.VERSION, "cases": n, "backend": C.BACKEND,
        "retrievalHit": round(hit / max(n_eval, 1), 3),
        "keywordCoverage": round(kw_ok / max(n, 1), 3),
        "refuseCorrect": round(refuse_ok / n_ref, 3) if n_ref else None,
        "avgLatencyMs": int(lat / max(n, 1)),
        "details": rows,
    }
    if verbose:
        print(f"\n[玄玑评测] v{C.VERSION} 检索命中 {summary['retrievalHit']:.0%} "
              f"关键词覆盖 {summary['keywordCoverage']:.0%} 平均 {summary['avgLatencyMs']}ms")
    return summary


if __name__ == "__main__":
    print(json.dumps(run(), ensure_ascii=False, indent=2))
