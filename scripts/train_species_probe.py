#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""train_species_probe.py —— 用整个图鉴物种训练"种级判定"模型

目标：APP 里能直接回答"这是哪一种珊瑚"，而不是只给属或一串百分比。

模型（都只训练外挂小头，不动既有权重）：
    图像 → BioCLIP-2 视觉嵌入（768 维，L2 归一化）
        ├─ 线性探针 W（岭回归闭式解）        → 类别分数
        ├─ kNN 检索库（训练图嵌入 + 标签）    → 相似样例投票
        └─ 零样本文本相似度（图鉴提示词）      → 属先验 + 区域先验
    三路分数按权重融合（权重在验证集上选，测试集只做最终评测）

数据：`data/species_corpus/{学名}/*.jpg`
      —— 由 fetch_species_corpus.py 从 iNaturalist 研究级 + GBIF 观察记录重抓，
         覆盖图鉴里所有能拿到照片的物种。

划分：每个物种按 70% / 15% / 15% 分层切分（train / val / test），
      测试集全程不参与训练与权重选择。

产出：`data/agent/species_probe.npz`（W + labels + kNN 库）
      `data/agent/metrics.json`（实测 top-1 / top-3，前端直接展示）

用法：
    python scripts/train_species_probe.py --min-images 6 --max-per-species 16
"""
from __future__ import annotations

import argparse
import json
import random
import sys
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))

ROOT = Path(__file__).resolve().parent.parent
CORPUS = ROOT / "data" / "species_corpus"
AGENT_DIR = ROOT / "data" / "agent"
METRICS = AGENT_DIR / "metrics.json"
PROBE = AGENT_DIR / "species_probe.npz"


# ---------------------------------------------------------------- 语料
def collect(min_images: int) -> dict[str, list[Path]]:
    out = {}
    for d in sorted(CORPUS.glob("*")):
        if not d.is_dir():
            continue
        imgs = sorted(list(d.glob("*.jpg")) + list(d.glob("*.png")))
        if len(imgs) >= min_images:
            out[d.name.replace("_", " ")] = imgs
    return out


def embed_all(paths: list[Path]) -> np.ndarray:
    """批量提特征；单张失败用零向量占位（后续按范数过滤）。"""
    from PIL import Image
    from agent import species_id

    si = species_id.identifier()
    if not si._ensure_model():
        raise SystemExit(f"BioCLIP 不可用：{si._load_error}")
    out = []
    t0 = time.time()
    for i, p in enumerate(paths):
        try:
            img = Image.open(p).convert("RGB")
            f = si.embed_image(img)
            out.append(f.astype("float32") if np.isfinite(f).all() else np.zeros(768, dtype="float32"))
        except Exception:
            out.append(np.zeros(768, dtype="float32"))
        if (i + 1) % 200 == 0:
            print(f"  特征 {i+1}/{len(paths)} {(i+1)/max(time.time()-t0,1e-6):.1f} 张/s", flush=True)
    return np.stack(out)


# ---------------------------------------------------------------- 模型
def ridge_fit(X: np.ndarray, y: np.ndarray, C: int, lam: float = 1.0) -> np.ndarray:
    Y = np.zeros((len(y), C), dtype="float64")
    Y[np.arange(len(y)), y] = 1.0
    A = X.T @ X + lam * np.eye(X.shape[1])
    return np.linalg.solve(A, X.T @ Y).T.astype("float32")


def softmax(x: np.ndarray, axis: int = -1) -> np.ndarray:
    m = x.max(axis=axis, keepdims=True)
    e = np.exp(x - m)
    return e / np.clip(e.sum(axis=axis, keepdims=True), 1e-12, None)


def knn_votes(q: np.ndarray, bank: np.ndarray, bank_y: np.ndarray, C: int,
              k: int = 12, tau: float = 0.05) -> np.ndarray:
    """余弦检索 + 相似度加权投票，返回 (Nq, C) 的概率分布。"""
    sims = bank @ q.T                                   # (Nb, Nq)
    k = min(k, sims.shape[0])
    idx = np.argpartition(-sims, k - 1, axis=0)[:k]      # (k, Nq)
    out = np.zeros((q.shape[0], C), dtype="float64")
    for c in range(q.shape[0]):
        col = idx[:, c]
        w = sims[col, c]
        w = np.exp((w - w.max()) / tau)
        for s_i, wi in zip(col, w):
            out[c, int(bank_y[s_i])] += float(wi)
    return out / np.clip(out.sum(axis=1, keepdims=True), 1e-12, None)


def zeroshot_scores(q: np.ndarray, text_feat: np.ndarray, classes: list[str],
                    name2i: dict[str, int]) -> np.ndarray:
    """CLIP 零样本：图像嵌入 × 文本提示嵌入（cosine 相似度 → softmax）。"""
    idx = np.array([name2i.get(c, -1) for c in classes])
    Tf = np.stack([text_feat[i] if i >= 0 else np.zeros(text_feat.shape[1], dtype="float32")
                   for i in idx])
    sims = q @ Tf.T
    sims = np.where(idx[None, :] >= 0, sims, -1e4)
    return softmax(100.0 * sims, axis=1)


def acc(scores: np.ndarray, y: np.ndarray, k: int = 1) -> float:
    idx = np.argsort(-scores, axis=1)[:, :k]
    return float((idx == y[:, None]).any(1).mean())


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--min-images", type=int, default=6)
    ap.add_argument("--max-per-species", type=int, default=16)
    ap.add_argument("--test-ratio", type=float, default=0.15)
    ap.add_argument("--val-ratio", type=float, default=0.15)
    ap.add_argument("--lam", type=float, default=0.6)
    ap.add_argument("--lam-scan", type=str, default="",
                    help="逗号分隔的多个 λ，在 CV 上逐个评估选最优；为空则只用 --lam")
    ap.add_argument("--seed", type=int, default=42)
    args = ap.parse_args()

    data = collect(args.min_images)
    if len(data) < 5:
        raise SystemExit(f"语料不足：只有 {len(data)} 个物种达到 {args.min_images} 张")
    random.seed(args.seed)
    names = sorted(data.keys())
    paths: list[Path] = []
    labels: list[int] = []
    for ci, sp in enumerate(names):
        imgs = data[sp][: args.max_per_species]
        random.shuffle(imgs)
        for p in imgs:
            paths.append(p)
            labels.append(ci)
    print(f"[probe] 物种 {len(names)}，图片 {len(paths)}", flush=True)

    X = embed_all(paths)
    y = np.array(labels)
    keep = np.linalg.norm(X, axis=1) > 1e-6
    X, y = X[keep], y[keep]
    print(f"[probe] 有效特征 {int(keep.sum())}/{len(keep)}", flush=True)

    # 分层切分 train / val / test
    rng = np.random.default_rng(args.seed)
    tr, va, te = [], [], []
    for ci in range(len(names)):
        idx = np.where(y == ci)[0]
        rng.shuffle(idx)
        n = len(idx)
        n_te = max(1, int(round(n * args.test_ratio)))
        n_va = max(1, int(round(n * args.val_ratio)))
        te += list(idx[:n_te])
        va += list(idx[n_te:n_te + n_va])
        tr += list(idx[n_te + n_va:])
    tr, va, te = map(np.array, (tr, va, te))

    W = ridge_fit(X[tr], y[tr], len(names), lam=args.lam)
    p_probe_va = softmax(X[va] @ W.T)
    p_probe_te = softmax(X[te] @ W.T)

    p_knn_va = knn_votes(X[va], X[tr], y[tr], len(names))
    p_knn_te = knn_votes(X[te], X[tr], y[tr], len(names))

    # 零样本（图鉴提示词）
    zs_va = zs_te = None
    try:
        from agent import species_id as _sid
        si = _sid.identifier()
        si._ensure_model()
        name2i = {sp["scientificName"]: i for i, sp in enumerate(si.species)}
        tf = si._text_feat
        zs_va = zeroshot_scores(X[va], tf, names, name2i)
        zs_te = zeroshot_scores(X[te], tf, names, name2i)
    except Exception as e:
        print("[probe] 零样本分支不可用：", e, flush=True)
        tf = name2i = None

    print(f"[probe] 切分：train {len(tr)} / val {len(va)} / test {len(te)}", flush=True)
    print(f"[probe] 探针  val top-1 {acc(p_probe_va, y[va]):.1%}  test top-1 {acc(p_probe_te, y[te]):.1%}"
          f"  test top-3 {acc(p_probe_te, y[te], 3):.1%}", flush=True)
    print(f"[probe] kNN   val top-1 {acc(p_knn_va, y[va]):.1%}  test top-1 {acc(p_knn_te, y[te]):.1%}"
          f"  test top-3 {acc(p_knn_te, y[te], 3):.1%}", flush=True)
    if zs_te is not None:
        print(f"[probe] 零样本 val top-1 {acc(zs_va, y[va]):.1%}  test top-1 {acc(zs_te, y[te]):.1%}"
              f"  test top-3 {acc(zs_te, y[te], 3):.1%}", flush=True)

    # 权重选择：在 dev(train+val) 上做 5 折交叉验证，比单次验证稳
    dev_idx = np.concatenate([tr, va])
    dev_X, dev_y = X[dev_idx], y[dev_idx]
    cv = np.random.default_rng(args.seed)
    folds = [[] for _ in range(5)]
    for ci in range(len(names)):
        idx = np.where(dev_y == ci)[0]
        cv.shuffle(idx)
        for j, ix in enumerate(idx):
            folds[j % 5].append(ix)
    # ★ 速度优化：每折的 kNN/零样本概率与 λ 无关，只算一次；
    #   探针概率依赖 λ，放进 λ 外层循环 —— 总开销 ≈ 3×5 次 ridge_fit（768 维闭式解，秒级）。
    fold_cache = []   # [(hold_idx, kf, zf, fy), ...] —— 与 λ 无关的部分
    for f in range(5):
        hold = np.array(folds[f], dtype="int64")
        keep_mask = np.ones(len(dev_y), dtype=bool)
        keep_mask[hold] = False
        keep = np.where(keep_mask)[0]
        kf = knn_votes(dev_X[hold], dev_X[keep], dev_y[keep], len(names))
        zf = (zeroshot_scores(dev_X[hold], tf, names, name2i) if zs_va is not None else None)
        fold_cache.append((hold, dev_X[keep], dev_y[keep], kf, zf, dev_y[hold]))

    lams = ([float(v) for v in args.lam_scan.split(",") if v.strip()]
            if args.lam_scan else [args.lam])
    combos = []
    for wp in (1.0, 0.9, 0.8, 0.7, 0.6, 0.5, 0.4):
        for wk in (0.0, 0.1, 0.2, 0.3, 0.4):
            wz = max(0.0, round(1 - wp - wk, 2))
            if wp + wk + wz > 1.001 or (wp == 0 and wk == 0):
                continue
            combos.append((wp, wk, wz))

    best = (args.lam, 0.5, 0.3, -1.0)
    for lam in lams:
        for wp, wk, wz in combos:
            tot, n = 0.0, 0
            for hold, keep_X, keep_y, kf, zf, fy in fold_cache:
                Wf = ridge_fit(keep_X, keep_y, len(names), lam=lam)
                pf = softmax(dev_X[hold] @ Wf.T)
                fused = wp * pf + wk * kf + wz * (zf if zf is not None else 0)
                tot += acc(fused, fy) * len(fy)
                n += len(fy)
            a = tot / max(n, 1)
            if a > best[3] + 1e-9:
                best = (lam, wp, wk, a)
    lam, wp, wk, val_acc = best
    if args.lam_scan:
        print(f"[probe] λ 扫描：最优 λ={lam}（5 折 CV top-1 {val_acc:.1%}）", flush=True)
    W = ridge_fit(X[tr], y[tr], len(names), lam=lam)
    p_probe_va = softmax(X[va] @ W.T)
    p_probe_te = softmax(X[te] @ W.T)
    wz = max(0.0, 1 - wp - wk)
    fused_te = wp * p_probe_te + wk * p_knn_te + wz * (zs_te if zs_te is not None else 0)
    t1, t3 = acc(fused_te, y[te]), acc(fused_te, y[te], 3)
    zs_tr = None
    if zs_te is not None:
        tf, name2i = _zs_tf(names)
        zs_tr = zeroshot_scores(X[tr], tf, names, name2i)
    tr_acc = acc(wp * softmax(X[tr] @ W.T)
                 + wk * knn_votes(X[tr], X[tr], y[tr], len(names))
                 + wz * (zs_tr if zs_tr is not None else 0), y[tr])
    print(f"[probe] 融合权重 探针 {wp:.1f} / kNN {wk:.1f} / 零样本 {wz:.1f}"
          f"（5 折交叉验证 top-1 {val_acc:.1%}）", flush=True)
    print(f"[probe] ★ 最终：测试 top-1 {t1:.1%}，top-3 {t3:.1%}（train top-1 {tr_acc:.1%}）", flush=True)

    AGENT_DIR.mkdir(parents=True, exist_ok=True)
    np.savez(PROBE, W=W, labels=np.array(names, dtype=object),
             bank=X[tr].astype("float32"), bank_y=y[tr].astype("int32"))
    metrics = {}
    if METRICS.exists():
        try:
            metrics = json.loads(METRICS.read_text(encoding="utf-8"))
        except Exception:
            metrics = {}
    metrics["speciesEval"] = {
        "species": len(names),
        "images": int(len(y)),
        "trainImages": int(len(tr)), "valImages": int(len(va)), "testImages": int(len(te)),
        "probeTop1": round(t1, 4), "probeTop3": round(t3, 4),
        "trainTop1": round(float(tr_acc), 4),
        "branchTop1": {
            "linearProbe": round(acc(p_probe_te, y[te]), 4),
            "knnRetrieval": round(acc(p_knn_te, y[te]), 4),
            "zeroShot": (round(acc(zs_te, y[te]), 4) if zs_te is not None else None),
        },
        "fusion": {"probe": wp, "knn": wk, "zeroShot": wz},
        "note": "全图鉴物种：iNaturalist 研究级 + GBIF 开放集重采；7:1.5:1.5 分层切分，"
                "权重在验证集选，测试集仅用于最终评测",
        "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }
    metrics["updatedAt"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    METRICS.write_text(json.dumps(metrics, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"[probe] 已保存 {PROBE}（{len(names)} 类）→ metrics.json", flush=True)
    # 指标落盘后自动同步前端展示（AI识别页能力卡 + 官网能力表格 + 科普技术引擎数据源）
    try:
        import subprocess, sys
        sync = Path(__file__).resolve().with_name("sync_model_metrics.py")
        subprocess.run([sys.executable, str(sync)], check=False, timeout=60)
    except Exception as _e:
        print(f"[probe] 指标同步脚本未执行（不影响训练）：{_e}", flush=True)
    return 0


def _zs_tf(names):
    from agent import species_id as _sid
    si = _sid.identifier()
    si._ensure_model()
    name2i = {sp["scientificName"]: i for i, sp in enumerate(si.species)}
    return si._text_feat, name2i


if __name__ == "__main__":
    raise SystemExit(main())
