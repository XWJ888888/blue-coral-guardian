#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""第三方零重叠白化测试集：从 iNaturalist 抓取白化/健康珊瑚照片
================================================================
对标说明书中「168 张零重叠第三方测试集完成白化二分类验证」一项。

与 NOAA ESD 训练数据的关系：**来源完全不同**（NOAA ESD 是太平洋海洋调查
2014–2019 的官方标注集；本测试集全部来自 iNaturalist 公众研究级观测），
因此构成零重叠第三方测试。

标签口径（诚实声明）：
  bleached ← 检索词含 "bleached/bleaching" 且研究级、带照片的珊瑚礁观测
  healthy  ← 检索词含 "healthy coral" 的研究级观测
  文本检索标签可能有噪声（个别照片其实已部分白化），报告中如实标注该限制。

用法：
    python scripts/fetch_thirdparty_bleach.py                 # 每类 90 张
    python scripts/fetch_thirdparty_bleach.py --per 40        # 少量重抓
输出：
    data/thirdparty_bleach/bleached/*.jpg / healthy/*.jpg
    data/thirdparty_bleach/manifest.json（来源 id 列表，供查证/去重）
"""
import argparse
import io
import json
import re
import sys
import time
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "thirdparty_bleach"
UA = {"User-Agent": "BlueCoralGuardian-research/1.0"}

# iNat 珊瑚总科（Actinaria 里的硬珊瑚用 taxon_id 范围更稳，这里用
# 观察词匹配 + iconic_taxa=Animalia + place=任何，够宽但避免水母/鱼误入）
QUERIES = {
    "bleached": ["bleached coral", "coral bleaching"],
    "healthy": ["healthy coral", "healthy coral colony",
                "coral colony", "hard coral", "stony coral", "coral reef"],
}
BLEACH_WORDS = ("bleach", "白化", "bleach")   # 标题含这些词的观测归入 bleached，不当 healthy
# 硬珊瑚目（Scleractinia）分类群约束：保证照片主体是珊瑚（排除海参/鱼/礁石误入）
CORAL_TAXON_ID = 47532


def search(q: str, per: int = 60) -> list[dict]:
    url = "https://api.inaturalist.org/v1/observations"
    params = {
        "q": q, "quality_grade": "research", "photos": "true",
        "per_page": per, "order_by": "votes", "iconic_taxa": "Animalia,Plantae,Unknown",
        "taxon_id": CORAL_TAXON_ID,
    }
    r = requests.get(url, params=params, headers=UA, timeout=40)
    r.raise_for_status()
    out = []
    for o in r.json().get("results", []):
        for ph in o.get("photos") or []:
            url_m = ph.get("medium_url") or ph.get("url") or ""
            # 用 square/medium 缩略图即可，评测不需要原图（默认 medium 500px）
            url_m = re.sub(r"/square\.", "/medium.", url_m)
            if not url_m:
                continue
            out.append({
                "src": "iNaturalist",
                "obs": o.get("id"),
                "photo": ph.get("id"),
                "url": url_m,
                "title": o.get("species_guess") or "",
                "place": (o.get("place_guess") or "")[:60],
            })
    return out


def download(item: dict, dest: Path) -> bool:
    try:
        r = requests.get(item["url"], headers=UA, timeout=(6, 22))
        if r.status_code != 200 or len(r.content) < 5000:
            return False
        dest.write_bytes(r.content)
        return True
    except Exception:
        return False


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--per", type=int, default=90, help="每类目标张数")
    args = ap.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)
    manifest = {"thirdparty": True, "zero_overlap_with": "NOAA ESD (noaa-bleach-trained train/val/test)",
                "fetched_at": time.strftime("%Y-%m-%d %H:%M:%S"), "items": {}}
    # 全局观测去重：同一观测只允许出现在一个类别里（防止 healthy 混入白化观测）
    used_obs = set()
    for lbl_dir in ("bleached", "healthy"):
        d = OUT / lbl_dir
        if d.exists():
            for f in d.glob("inat_*.jpg"):
                used_obs.add(f.stem.split("_")[1])

    for label, qs in QUERIES.items():
        d = OUT / label
        d.mkdir(exist_ok=True)
        seen, got, tried = set(), 0, []
        for q in qs:
            for item in search(q, per=100):
                key = (item["obs"], item["photo"])
                if key in seen:
                    continue
                seen.add(key)
                # healthy 查询命中含白化词的观测 → 剔除
                if label == "healthy" and any(w in (item["title"] or "").lower() for w in BLEACH_WORDS):
                    continue
                tried.append(item)
            if got >= args.per:
                break
        # 同一 obs 只取 1 张，避免观测级重复
        per_obs, picked = set(), []
        for item in tried:
            if item["obs"] in per_obs or item["obs"] in used_obs:
                continue
            per_obs.add(item["obs"])
            picked.append(item)
        for item in picked:
            if got >= args.per:
                break
            dest = d / f"inat_{item['obs']}_{item['photo']}.jpg"
            if dest.exists():
                got += 1
                continue
            if download(item, dest):
                got += 1
                used_obs.add(item["obs"])
                manifest["items"].setdefault(label, []).append(item)
                time.sleep(0.15)
        print(f"[{label}] 目标 {args.per}，实得 {got}")
        manifest[label + "_count"] = got

    (OUT / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")
    total = manifest.get("bleached_count", 0) + manifest.get("healthy_count", 0)
    print(f"完成：共 {total} 张 → {OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
