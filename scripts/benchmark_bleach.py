#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""白化模型真实准确率实测：用项目自带 test_ip 标注集跑主/副模型 + 共识。

不依赖 torch 之外的新库；复用 open_models 的加载器与契约。
用法（务必用装好依赖的 venv）：
    D:/coral-venv/Scripts/python.exe scripts/benchmark_bleach.py
"""
import os
import sys
import time
from pathlib import Path

os.environ.setdefault("CORAL_OPEN_SPECIES", "0")  # BioCLIP 未下完时跳过属级
sys.path.insert(0, str(Path(__file__).resolve().parent))

import torch  # noqa: E402
from PIL import Image  # noqa: E402
from open_models import load_open_bleach  # noqa: E402

DATA = Path("data/processed/bleaching_ip/test_ip")
# 目录名 → canonical 标签
LABEL_OF_DIR = {"healthy": "healthy", "bleached": "bleached", "dead": "dead"}


def collect():
    items = []
    for dname, label in LABEL_OF_DIR.items():
        d = DATA / dname
        if not d.exists():
            continue
        for p in sorted(d.glob("*.jpg")):
            items.append((p, label))
    return items


def predict_bundle(bundle, img):
    """复刻 serve_fusion 的单模型推理：tf → tensor → model → softmax。"""
    x = bundle["tf"](img.convert("RGB")).unsqueeze(0)
    with torch.no_grad():
        logits = bundle["model"](x)
    probs = torch.softmax(logits / bundle.get("temp", 1.0), dim=1)[0].tolist()
    classes = bundle["classes"]
    idx = max(range(len(probs)), key=lambda i: probs[i])
    return classes[idx], probs[idx], {classes[i]: round(probs[i], 4) for i in range(len(classes))}


def main():
    items = collect()
    print(f"实测样本：{len(items)} 张（{DATA}）")
    if not items:
        print("未找到标注测试图，跳过。")
        return

    t0 = time.time()
    print("加载白化主模型 (Beit 三分类) + 副模型 (NOAA ViT)...", flush=True)
    primary, alt = load_open_bleach(tta=True)
    print(f"模型加载耗时 {time.time()-t0:.1f}s", flush=True)

    results = []
    for p, gt in items:
        img = Image.open(p)
        lab1, conf1, prob1 = predict_bundle(primary, img)
        lab2, conf2, prob2 = predict_bundle(alt, img)
        # NOAA 二分类没有 dead；共识：两模型一致才高置信，否则取主模型但标记分歧
        agree = (lab1 == lab2)
        final = lab1  # 主模型为准（三分类，覆盖 dead）
        ok = (final == gt)
        results.append({
            "file": p.name, "gt": gt, "primary": lab1, "pconf": round(conf1, 3),
            "alt": lab2, "aconf": round(conf2, 3), "agree": agree,
            "final": final, "ok": ok,
        })
        flag = "OK" if ok else "XX"
        print(f"  [{flag}] {p.name[:38]:38s} gt={gt:8s} 主={lab1:8s}({conf1:.2f}) 副={lab2:8s}({conf2:.2f}) {'一致' if agree else '分歧'}", flush=True)

    n = len(results)
    acc = sum(r["ok"] for r in results) / n
    p_acc = sum(r["primary"] == r["gt"] for r in results) / n
    a_acc = sum(r["alt"] == r["gt"] for r in results) / n
    agree_n = sum(r["agree"] for r in results)
    print("\n========== 实测结果（真实标注集）==========")
    print(f"样本数            : {n}")
    print(f"主模型(Beit)准确率 : {p_acc:.1%}")
    print(f"副模型(NOAA)准确率 : {a_acc:.1%}")
    print(f"共识采纳后准确率   : {acc:.1%}")
    print(f"双模型一致比例     : {agree_n/n:.1%}")
    print(f"总耗时            : {time.time()-t0:.1f}s")
    print("==========================================")

    # 存 JSON 供 demo 展示
    import json
    out = Path("data/bleach_benchmark_result.json")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({
        "n": n, "primary_acc": round(p_acc, 4), "alt_acc": round(a_acc, 4),
        "consensus_acc": round(acc, 4), "agree_rate": round(agree_n/n, 4),
        "elapsed_s": round(time.time()-t0, 1), "samples": results,
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"结果已保存: {out}")


if __name__ == "__main__":
    main()
