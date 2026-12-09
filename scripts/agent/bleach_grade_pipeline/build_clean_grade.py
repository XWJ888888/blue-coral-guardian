#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""白化图库 v1 清洗与分级。

输入：DATA/_bleach_grade_work/scores.jsonl（全量模型+颜色打分）
输出：DATA/bleach_grade_v1/
  grades/{healthy,pale,partial,mostly,full,dead}/ 清洗后可训练图片
  quarantine/  存疑（不计入训练，保留待复核）
  rejected/    明确错误（不计入训练，保留留痕）
  manifest.jsonl  每张图片的决策、分数、来源、许可证
  report.json  规则版本与统计
"""
from __future__ import annotations

import json
import shutil
from collections import Counter
from pathlib import Path

REPO = Path("D:/blue-coral-guardian")
WORK = REPO / "DATA" / "_bleach_grade_work"
OUT = REPO / "DATA" / "bleach_grade_v1"
GRADES = ("healthy", "pale", "partial", "mostly", "full", "dead")
RULE_VERSION = "bleach_v1_20261207"

TP_MANIFEST = REPO / "CODE/data/thirdparty_bleach/manifest.json"


def decide(r: dict) -> tuple[str, str]:
    src = r["source"]
    lab = r.get("official", "")
    p, w, blur = r["p_bleach"], r["whiteish"], r["blur"]
    ab, ad = r["p_alt_b"], r["p_alt_d"]
    if blur < 8:
        return "quarantine", "blur"
    if src == "noaa":
        if lab == "CORAL":
            if p >= 0.85 and (w >= 0.03 or ab >= 0.5):
                return "reject", "healthy_label_but_bleached"
            if p >= 0.6:
                return "quarantine", "healthy_low_confidence"
            return "keep", "healthy"
        if p <= 0.15 and w < 0.05:
            return "reject", "bleached_label_but_healthy"
        if p < 0.45:
            return "quarantine", "bleached_low_confidence"
        return "keep", "bleached"
    if src == "thirdparty":
        if p >= 0.75:
            return "keep", "bleached"
        if p <= 0.30:
            return "keep", "healthy"
        return "quarantine", "thirdparty_disagree"
    if src == "bleaching_ip":
        if lab == "bleached" and p >= 0.6:
            return "keep", "bleached"
        if lab == "bleached" and p < 0.25:
            return "reject", "pseudo_bad"
        if lab == "healthy" and p <= 0.3:
            return "keep", "healthy"
        return "quarantine", "pseudo_uncertain"
    return "quarantine", "unknown_source"


def grade_of(r: dict, kind: str) -> tuple[str, float]:
    if kind == "healthy":
        return "healthy", round(1 - r["p_bleach"], 4)
    p, w, ad = r["p_bleach"], r["whiteish"], r["p_alt_d"]
    if ad > 0.7 and p < 0.4:
        return "dead", round(ad, 4)
    sev = 0.65 * p + 0.35 * min(w / 0.45, 1.0)
    g = "pale" if sev < 0.45 else "partial" if sev < 0.62 else "mostly" if sev < 0.78 else "full"
    return g, round(sev, 4)


def license_of(r: dict, tp_index: dict) -> str:
    if r["source"] == "noaa":
        return "NOAA ESD public domain (CC0-equivalent)"
    if r["source"] == "bleaching_ip":
        return "iNaturalist CC (derived patches; verify upstream)"
    if r["source"] == "thirdparty":
        return tp_index.get(Path(r["path"]).stem, {}).get("license", "iNaturalist CC (see manifest)")
    return "unknown"


def main():
    rows = [json.loads(l) for l in (WORK / "scores.jsonl").read_text(encoding="utf-8").splitlines()]
    tp = json.loads(TP_MANIFEST.read_text(encoding="utf-8")) if TP_MANIFEST.exists() else {}
    tp_index = {}
    for items in tp.get("items", {}).values():
        for it in items:
            if it.get("obs") and it.get("photo"):
                tp_index[f"inat_{it['obs']}_{it['photo']}"] = {
                    "license": it.get("license", "iNaturalist CC"),
                    "url": it.get("url", ""),
                }

    for g in GRADES:
        (OUT / "grades" / g).mkdir(parents=True, exist_ok=True)
    (OUT / "quarantine").mkdir(parents=True, exist_ok=True)
    (OUT / "rejected").mkdir(parents=True, exist_ok=True)

    actions = Counter()
    reasons = Counter()
    grade_counts = Counter()
    manifest = []
    for r in rows:
        action, reason = decide(r)
        actions[action] += 1
        reasons[reason] += 1
        grade = ""
        sev = None
        if action == "keep":
            grade, sev = grade_of(r, reason)
            grade_counts[grade] += 1
            dest_dir = OUT / "grades" / grade
        else:
            dest_dir = OUT / ("rejected" if action == "reject" else action)
        src = Path(r["path"])
        dest = dest_dir / f"{r['source']}__{r.get('split','x')}__{src.name}"
        try:
            if not dest.exists():
                shutil.copy2(src, dest)
        except Exception as e:
            action = "error"
            actions["error"] += 1
        rec = {
            "id": dest.stem,
            "source": r["source"],
            "split": r.get("split", ""),
            "official": r.get("official", ""),
            "action": action,
            "reason": reason,
            "grade": grade,
            "severity": sev,
            "p_bleach": r["p_bleach"],
            "p_alt_h": r.get("p_alt_h"),
            "p_alt_b": r.get("p_alt_b"),
            "p_alt_d": r.get("p_alt_d"),
            "whiteish": r.get("whiteish"),
            "blur": r.get("blur"),
            "license": license_of(r, tp_index),
            "origin_path": r["path"],
            "clean_path": str(dest),
        }
        manifest.append(rec)

    (OUT / "manifest.jsonl").write_text(
        "\n".join(json.dumps(x, ensure_ascii=False) for x in manifest), encoding="utf-8")

    report = {
        "rule_version": RULE_VERSION,
        "built_at": "2026-12-07",
        "input_total": len(rows),
        "actions": dict(actions),
        "reasons": dict(reasons),
        "grade_counts": dict(grade_counts),
        "thresholds": {
            "noaa_healthy_reject": "p_bleach>=0.85 and (whiteish>=0.03 or alt_bleached>=0.5)",
            "noaa_healthy_quarantine": "p_bleach>=0.6",
            "noaa_bleached_reject": "p_bleach<=0.15 and whiteish<0.05",
            "noaa_bleached_quarantine": "p_bleach<0.45",
            "thirdparty": "p_bleach>=0.75 keep bleached; <=0.30 keep healthy; else quarantine",
            "blur_quarantine": "blur<8",
            "severity": "0.65*p_bleach + 0.35*min(whiteish/0.45,1); pale<0.45 partial<0.62 mostly<0.78 full>=0.78",
            "dead": "alt_dead>0.7 and p_bleach<0.4",
        },
        "note": ("白化亚级为模型+颜色统计估计，标记为 provisional；"
                 "NOAA官方二分类标签为基准，第三方文本标签不直接采信。"),
    }
    (OUT / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
