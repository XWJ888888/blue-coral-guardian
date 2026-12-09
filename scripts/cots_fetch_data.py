#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""长棘海星（Acanthaster planci / crown-of-thorns starfish）专项检测
================================================================
方案：BioCLIP-2 视觉特征 + 线性探针（coral vs COTS 二分类），
     对图像滑窗切片推理 → 输出目标数量与坐标分布（热力点）。

数据：iNaturalist 研究级 Acanthaster planci 观测（敌害） vs
     项目已有物种语料中的珊瑚照片（对照）。两类源完全不同。
训练：sklearn LogisticRegression（BioCLIP 768 维特征，秒级）。

用法：
    python scripts/cots_fetch_data.py                 # 抓 COTS 图片
    python scripts/train_cots_detector.py             # 训练 + 输出 reports/cots_detector.json
输出：
    data/cots/{cots,coral}/*.jpg
    data/agent/cots_probe.npz + reports/cots_detector.json
"""
import argparse
import re
import sys
import time
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "cots"
UA = {"User-Agent": "BlueCoralGuardian-research/1.0"}
CORPUS = ROOT / "data" / "species_corpus"


def fetch_cots(per: int) -> tuple[int, int]:
    OUT.mkdir(parents=True, exist_ok=True)
    pos, neg = OUT / "cots", OUT / "coral"
    pos.mkdir(exist_ok=True)
    neg.mkdir(exist_ok=True)
    # iNat taxon_id: Acanthaster planci = 50915（已核对）
    r = requests.get("https://api.inaturalist.org/v1/observations",
                     params={"taxon_id": 50915, "quality_grade": "research",
                             "photos": "true", "per_page": min(per * 2, 200)},
                     headers=UA, timeout=45)
    r.raise_for_status()
    got = 0
    for o in r.json().get("results", []):
        if got >= per:
            break
        for ph in o.get("photos") or []:
            url = re.sub(r"/square\.", "/medium.", ph.get("url") or "")
            if not url:
                continue
            dest = pos / f"inat_{o['id']}_{ph['id']}.jpg"
            if dest.exists():
                got += 1
                continue
            try:
                rr = requests.get(url, headers=UA, timeout=(6, 20))
                if rr.status_code == 200 and len(rr.content) > 5000:
                    dest.write_bytes(rr.content)
                    got += 1
                    time.sleep(0.15)
            except Exception:
                pass
            if got >= per:
                break
    # 对照：从物种语料抽等量珊瑚图
    import random
    imgs = sorted(CORPUS.glob("*/*.jpg"))
    random.Random(42).shuffle(imgs)
    for p in imgs[:per]:
        dest = neg / p.name
        if not dest.exists():
            import shutil
            shutil.copy(p, dest)
    return got, min(len(imgs), per)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--per", type=int, default=120)
    args = ap.parse_args()
    n_pos, n_neg = fetch_cots(args.per)
    print(f"COTS {n_pos} 张 | 珊瑚对照 {n_neg} 张 → {OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
