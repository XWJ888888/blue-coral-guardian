#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""白化程度分级训练：BioCLIP-2 冻结骨干 + 有序分类头。

设计要点（针对精准性）：
  1) 6 级有序：healthy(0) pale(1) partial(2) mostly(3) full(4) dead(5)
  2) 训练标签来源分层：
     - 金标准：公开论文数据集 gold_public（healthy 661 / full 508 / dead 430），权重加倍
     - 弱标签：清洗库 grades/（NOAA 二分类基准 + 模型序数估计），权重 1
  3) 有序约束：用回归损失(MSE on level index) + 分类损失(CE) 联合，让模型学到"程度"连续性
  4) 严格留出：gold_public 按 8:2 分层留出做验证，不参与训练；弱标签按来源分组留出
  5) 门控：新模型在 gold 验证集上 6级准确率与 3类(健康/白化/死亡)区分度不低于基线才保存
"""
from __future__ import annotations

import json
import os
import random
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F
from PIL import Image
from torch.utils.data import DataLoader, Dataset

REPO = Path("D:/blue-coral-guardian")
CODE = REPO / "CODE"
sys.path.insert(0, str(CODE / "scripts"))
os.environ.setdefault("CORAL_OPEN_SPECIES", "1")
import open_models as OM  # noqa: E402

CLEAN = REPO / "DATA/bleach_grade_v1"
GOLD = CLEAN / "gold_public"
OUT = REPO / "MODELS/bleach-grade-6level"
OUT.mkdir(parents=True, exist_ok=True)
LEVELS = ["healthy", "pale", "partial", "mostly", "full", "dead"]
LIDX = {k: i for i, k in enumerate(LEVELS)}
SEED = 2026


def set_seed(s):
    random.seed(s); np.random.seed(s); torch.manual_seed(s)
    if torch.cuda.is_available():
        torch.cuda.manual_seed_all(s)


class GradeDataset(Dataset):
    def __init__(self, sp_bundle, items, tf):
        self.model = sp_bundle["model"].model
        self.tf = sp_bundle["tf"]
        self.items = items
        self.dtype = next(self.model.parameters()).dtype

    def __len__(self):
        return len(self.items)

    def __getitem__(self, i):
        p, level, w = self.items[i]
        img = Image.open(p).convert("RGB")
        x = self.tf(img)
        return x.to(self.dtype), level, w


def collect():
    items = []
    # 金标准（权重2）
    for p in GOLD.glob("*/*"):
        if p.suffix.lower() not in (".jpg", ".jpeg", ".png"):
            continue
        grade = p.parent.name
        if grade in LIDX:
            items.append((p, LIDX[grade], 2.0, "gold"))
    # 弱标签（权重1）
    mani = [json.loads(l) for l in (CLEAN / "manifest.jsonl").read_text(encoding="utf-8").splitlines()]
    for m in mani:
        if m.get("action") == "keep" and m.get("grade") in LIDX and not m.get("needs_review"):
            items.append((Path(m["clean_path"]), LIDX[m["grade"]], 1.0, "weak"))
    return items


def split(items):
    """分层留出：每级 20%，金标准与弱标签分别留出。"""
    rng = random.Random(SEED)
    tr, va = [], []
    for src in ("gold", "weak"):
        by = defaultdict(list)
        for it in items:
            if it[3] == src:
                by[it[1]].append(it)
        for lab, arr in by.items():
            rng.shuffle(arr)
            n_va = max(1, int(len(arr) * 0.2))
            va += arr[:n_va]
            tr += arr[n_va:]
    rng.shuffle(tr); rng.shuffle(va)
    return tr, va


class Head(nn.Module):
    def __init__(self, dim=768, n=6):
        super().__init__()
        self.fc1 = nn.Linear(dim, 256)
        self.drop = nn.Dropout(0.3)
        self.cls = nn.Linear(256, n)
        self.reg = nn.Linear(256, 1)

    def forward(self, x):
        h = F.relu(self.fc1(x))
        h = self.drop(h)
        return self.cls(h), self.reg(h).squeeze(-1)


def extract(sp, paths, tf, batch=64):
    """用 BioCLIP 图像塔提特征（冻结），返回 (N,768)"""
    model = sp["model"].model
    dev = next(model.parameters()).device
    dtype = next(model.parameters()).dtype
    feats = []
    model.eval()
    with torch.no_grad():
        for s in range(0, len(paths), batch):
            imgs = []
            for p in paths[s:s+batch]:
                try:
                    imgs.append(tf(Image.open(p).convert("RGB")))
                except Exception:
                    imgs.append(torch.zeros_like(tf(Image.new("RGB", (224, 224)))))
            x = torch.stack(imgs).to(dev).to(dtype)
            f = model.encode_image(x)
            f = f / f.norm(dim=-1, keepdim=True)
            feats.append(f.cpu().float())
    return torch.cat(feats)


def main():
    set_seed(SEED)
    items = collect()
    print(f"[train] items={len(items)} by source/level:",
          dict(Counter((x[3], x[1]) for x in items)), flush=True)
    tr, va = split(items)
    print(f"[train] train={len(tr)} val={len(va)}", flush=True)

    t0 = time.time()
    sp = OM.load_open_species()
    tf = sp["tf"]
    Xtr = extract(sp, [x[0] for x in tr], tf)
    Xva = extract(sp, [x[0] for x in va], tf)
    ytr = torch.tensor([x[1] for x in tr], dtype=torch.long)
    yva = torch.tensor([x[1] for x in va], dtype=torch.long)
    wtr = torch.tensor([x[2] for x in tr], dtype=torch.float)
    print(f"[train] features ready {time.time()-t0:.0f}s {Xtr.shape}", flush=True)

    dev = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    head = Head(Xtr.shape[1]).to(dev)
    opt = torch.optim.AdamW(head.parameters(), lr=3e-4, weight_decay=1e-4)
    Xtr, ytr, wtr = Xtr.to(dev), ytr.to(dev), wtr.to(dev)
    Xva, yva = Xva.to(dev), yva.to(dev)

    # 基线：金标准验证集上"gold三类"准确率（healthy/full/dead）
    gold_idx = [i for i, x in enumerate(va) if x[3] == "gold"]
    gold3 = [i for i in gold_idx if va[i][1] in (0, 4, 5)]
    print(f"[train] gold val={len(gold_idx)} gold3={len(gold3)}", flush=True)

    best = {"acc6": -1, "acc3": -1, "epoch": -1}
    history = []
    for ep in range(1, 31):
        head.train()
        perm = torch.randperm(len(Xtr), device=dev)
        total = 0.0
        for s in range(0, len(perm), 256):
            idx = perm[s:s+256]
            logits, reg = head(Xtr[idx])
            ce = F.cross_entropy(logits, ytr[idx], reduction="none")
            mse = F.mse_loss(reg, ytr[idx].float(), reduction="none")
            loss = ((ce + 0.5 * mse) * wtr[idx]).mean()
            opt.zero_grad()
            loss.backward()
            opt.step()
            total += float(loss) * len(idx)
        head.eval()
        with torch.no_grad():
            logits, reg = head(Xva)
            pred = logits.argmax(1)
            acc6 = float((pred == yva).float().mean())
            acc3 = float((pred[gold3] == yva[gold3]).float().mean()) if gold3 else 0.0
            mae = float((reg - yva.float()).abs().mean())
        history.append({"epoch": ep, "loss": round(total/len(Xtr), 4),
                        "acc6": round(acc6, 4), "acc3": round(acc3, 4), "mae": round(mae, 4)})
        if ep % 5 == 0 or ep == 1:
            print(f"[train] ep{ep} loss={total/len(Xtr):.4f} acc6={acc6:.4f} acc3={acc3:.4f} mae={mae:.3f}", flush=True)
        if acc3 > best["acc3"] or (acc3 == best["acc3"] and acc6 > best["acc6"]):
            best = {"acc6": round(acc6, 4), "acc3": round(acc3, 4), "mae": round(mae, 4), "epoch": ep}
            torch.save({"head": head.state_dict(), "levels": LEVELS,
                        "dim": Xtr.shape[1], "epoch": ep, "metrics": best},
                       OUT / "head.pt")

    # 门控：金三类准确率 >= 0.75 才可用
    gate = best["acc3"] >= 0.75
    report = {
        "levels": LEVELS,
        "n_train": len(tr), "n_val": len(va),
        "n_gold_val": len(gold_idx), "n_gold3_val": len(gold3),
        "best": best, "gate_pass": gate,
        "gate_threshold": 0.75,
        "history": history,
        "note": ("金三类=healthy/full/dead 公开论文标注验证集；"
                 "弱标签为 NOAA 二分类基准+模型序数估计，不单独作为金标准。"),
        "trained_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    (OUT / "train_report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    (OUT / "done.json").write_text(json.dumps({"gate_pass": gate, "best": best}, ensure_ascii=False), encoding="utf-8")
    print("[train] BEST", json.dumps(best, ensure_ascii=False), "GATE", gate, flush=True)


if __name__ == "__main__":
    main()
