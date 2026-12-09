#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""种级识别：地理隔离留出评测（对标说明书的「留本地地理隔离留出集」验证口径）
================================================================================
为什么需要它：train_species_probe 的随机分层切分**按图片**切，同一观测的多张照片
（同一次拍摄、同一群落）可能跨 train/test —— 泛化成绩有被"近重复泄漏"抬高的风险。
本脚本做两级更严的评测：

  L1 观测级切分（无泄漏）：同一 obs 的照片只能出现在同一边；
  L2 地理隔离留出（leave-one-region-out）：
     每个观测按 iNat 元数据的经纬度 → 绑定 39 个监测点位（reef_regions）中最近者
     作为"区域"；对每个区域 r，把 **r 内的所有观测**全部从训练中剔除，重训线性探针，
     只在 r 上评测 —— 模型从未见过该海域的任何样本。
     这是对"换一片海还认不认得"的最严检验。

L2 每折都要重训探针，但 Ridge 闭式解秒级；特征只抽一次。
输出：reports/geo_isolated_eval.json
"""
import json
import re
import sys
import time
from collections import defaultdict
from pathlib import Path

import numpy as np
import requests

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))
from train_species_probe import collect, embed_all, ridge_fit, softmax, acc  # noqa: E402

OUT = ROOT / "reports" / "geo_isolated_eval.json"
UA = {"User-Agent": "BlueCoralGuardian-research/1.0"}
OBS_RE = re.compile(r"inat_(\d+)_\d+\.jpg$")


def obs_of(p: Path) -> str:
    m = OBS_RE.search(p.name)
    return m.group(1) if m else p.stem            # gbif 图片无 obs id → 单独一组


def fetch_locations(obs_ids: list[str]) -> dict[str, tuple[float, float]]:
    """批量取 iNat 观测坐标（100/次）。取不到的 obs 不参与 L2。"""
    out = {}
    ids = list(obs_ids)
    for i in range(0, len(ids), 100):
        chunk = ids[i:i + 100]
        try:
            r = requests.get("https://api.inaturalist.org/v1/observations",
                             params={"id": ",".join(chunk), "per_page": 200},
                             headers=UA, timeout=40)
            r.raise_for_status()
            for o in r.json().get("results", []):
                g = (o.get("geojson") or {}).get("coordinates")
                if g:
                    out[str(o["id"])] = (float(g[1]), float(g[0]))
        except Exception as e:
            print(f"[geo] 批量取坐标失败（{type(e).__name__}: {e}），跳过本批", flush=True)
        time.sleep(0.4)
    return out


def main() -> int:
    t0 = time.time()
    data = collect(6)
    names = sorted(data.keys())
    paths, labels, obs_ids = [], [], []
    for ci, sp in enumerate(names):
        for p in data[sp][:16]:
            paths.append(p)
            labels.append(ci)
            obs_ids.append(obs_of(p))
    y = np.array(labels)
    print(f"[geo] 物种 {len(names)}，图片 {len(paths)}，特征抽取中…", flush=True)
    X = embed_all(paths)
    keep = np.linalg.norm(X, axis=1) > 1e-6
    X, y = X[keep], y[keep]
    paths = [p for p, k in zip(paths, keep) if k]
    obs_ids = [o for o, k in zip(obs_ids, keep) if k]
    print(f"[geo] 有效特征 {len(y)}，耗时 {time.time()-t0:.0f}s", flush=True)

    # ---------- L1 观测级切分（无泄漏） ----------
    rng = np.random.default_rng(42)
    obs_list = sorted(set(obs_ids))
    rng.shuffle(obs_list)
    n_te_obs = max(1, int(len(obs_list) * 0.15))
    te_obs = set(obs_list[:n_te_obs])
    te = np.array([i for i, o in enumerate(obs_ids) if o in te_obs], dtype="int64")
    tr = np.array([i for i, o in enumerate(obs_ids) if o not in te_obs], dtype="int64")
    W = ridge_fit(X[tr], y[tr], len(names), lam=0.6)
    p_te = softmax(X[te] @ W.T)
    acc_obs = acc(p_te, y[te])
    acc_obs3 = acc(p_te, y[te], 3)
    print(f"[L1 观测级切分] test obs {n_te_obs}/{len(obs_list)}  top-1 {acc_obs:.1%}  top-3 {acc_obs3:.1%}", flush=True)

    # ---------- L2 地理隔离留出 ----------
    uniq_obs = [o for o in obs_list if not o.startswith("gbif")]
    print(f"[geo] 取 {len(uniq_obs)} 个观测坐标…", flush=True)
    locs = fetch_locations(uniq_obs)
    have = [(o, locs[o]) for o in uniq_obs if o in locs]
    print(f"[geo] 有坐标观测 {len(have)}/{len(uniq_obs)}", flush=True)
    rep_l2 = {"n_regions": 0, "folds": []}
    if len(have) >= 30:
        try:
            from reef_regions import nearest_site
        except Exception:
            sys.path.insert(0, str(ROOT / "scripts"))
            from reef_regions import nearest_site  # noqa: E402
        region_of_obs = {o: nearest_site(lat, lon)["site"]["id"] for o, (lat, lon) in have}
        obs_region = {obs_ids[i]: region_of_obs.get(obs_ids[i]) for i in range(len(obs_ids))}
        regions = defaultdict(list)
        for o, r in region_of_obs.items():
            regions[r].append(o)
        print(f"[L2] 区域数 {len(regions)}：{dict((k, len(v)) for k, v in regions.items())}", flush=True)
        for r, obs_r in sorted(regions.items()):
            te_idx = np.array([i for i, o in enumerate(obs_ids) if obs_region.get(o) == r], dtype="int64")
            tr_idx = np.array([i for i, o in enumerate(obs_ids) if obs_region.get(o) != r
                               or obs_region.get(o) is None], dtype="int64")
            if len(te_idx) < 25 or len(set(y[te_idx].tolist())) < 8:
                continue                      # 区域太小测不出意义
            Wr = ridge_fit(X[tr_idx], y[tr_idx], len(names), lam=0.6)
            pr = softmax(X[te_idx] @ Wr.T)
            a1, a3 = acc(pr, y[te_idx]), acc(pr, y[te_idx], 3)
            rep_l2["folds"].append({
                "region": r, "n_test": int(len(te_idx)),
                "n_species": int(len(set(y[te_idx].tolist()))),
                "top1": round(a1, 4), "top3": round(a3, 4)})
            print(f"[L2] {r:<28} test {len(te_idx):>4} 张 / {len(set(y[te_idx].tolist())):>3} 种"
                  f"  top-1 {a1:.1%}  top-3 {a3:.1%}", flush=True)
        rep_l2["n_regions"] = len(rep_l2["folds"])
        if rep_l2["folds"]:
            w = np.array([f["n_test"] for f in rep_l2["folds"]], dtype=float)
            v = np.array([f["top1"] for f in rep_l2["folds"]])
            rep_l2["weighted_top1"] = round(float((w * v).sum() / w.sum()), 4)

    rep = {
        "l1_observation_split": {"test_images": int(len(te)), "test_obs": n_te_obs,
                                 "top1": round(acc_obs, 4), "top3": round(acc_obs3, 4),
                                 "note": "同一观测不跨 train/test，消除近重复泄漏"},
        "l2_leave_region_out": rep_l2,
        "note_l2": "每个区域的所有观测从训练剔除后重训探针，模型从未见过该海域样本",
        "runtime_sec": round(time.time() - t0),
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"完成 → {OUT}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
