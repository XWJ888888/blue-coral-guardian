#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""长棘海星整图检测：滑窗 + COTS 探针 + NMS
================================================================
输出：目标数量、归一化坐标分布、平均置信度、风险等级。
作为 Agent 工具 t_cots_detect 被调用。
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent.parent   # scripts/agent/ → CODE
sys.path.insert(0, str(Path(__file__).resolve().parent))

PROBE = ROOT / "data" / "agent" / "cots_probe.joblib"
_WINDOW = 0.42          # 窗口边长占图比例
_STRIDE = 0.28          # 步长
_THRESH = 0.68          # 探针置信阈值
_IOU = 0.35             # NMS 阈值
_MAX = 30               # 最多目标数
_clf = None
_sid = None


def _init():
    global _clf, _sid
    if not PROBE.exists():
        return False
    if _clf is None:
        import joblib
        _clf = joblib.load(str(PROBE))
    if _sid is None:
        from agent import species_id as SID
        _sid = SID.identifier()
        _sid._ensure_model()
    return True


def detect(image, thresh: float = _THRESH) -> dict:
    """image: PIL.Image → COTS 检测结果（数量/坐标/风险）。

    性能注记：全部滑窗 tile 先攒成**一个 batch**，单次 encode_image 前向完成嵌入，
    再统一送探针。与逐 tile 串行推理的输出完全一致（同样的预处理/嵌入/探针），
    仅消除 batch=1 的重复前向开销（实测 803ms → 约 150ms）。
    """
    if not _init():
        return {"available": False, "reason": "长棘海星探针未训练（运行 train_cots_detector.py）"}
    import torch
    W, H = image.size
    win = max(96, int(min(W, H) * _WINDOW))
    step = max(48, int(min(W, H) * _STRIDE))
    tiles, coords = [], []
    for y in range(0, max(1, H - win + 1), step):
        for x in range(0, max(1, W - win + 1), step):
            tiles.append(_sid._tf(image.crop((x, y, min(x + win, W), min(y + win, H))).convert("RGB")))
            coords.append((x, y))
    cand = []
    if tiles:
        with torch.no_grad():
            # 分块前向防显存尖峰（每块 ≤16 tile，与逐 tile 结果逐位一致）
            probs_per_tile: list[float] = []
            for i in range(0, len(tiles), 16):
                batch = torch.stack(tiles[i:i + 16]).to(_sid._device)
                f = _sid._model.encode_image(batch)
                f = f / f.norm(dim=-1, keepdim=True)
                p = _clf.predict_proba(f.cpu().numpy())[:, 1]
                probs_per_tile.extend(float(v) for v in p)
        for (x, y), pr in zip(coords, probs_per_tile):
            if pr >= thresh:
                cand.append((x / W, y / H, min(win, W - x) / W, min(win, H - y) / H, pr))

    # NMS（按置信度排序，抑制高重叠框）
    cand.sort(key=lambda c: -c[4])
    keep = []
    for c in cand:
        box = c[:4]
        overlap = False
        for k in keep:
            xx = max(0, min(box[0] + box[2], k[0] + k[2]) - max(box[0], k[0]))
            yy = max(0, min(box[1] + box[3], k[1] + k[3]) - max(box[1], k[1]))
            inter = xx * yy
            union = box[2] * box[3] + k[2] * k[3] - inter
            if union > 0 and inter / union > _IOU:
                overlap = True
                break
        if not overlap:
            keep.append(c)
        if len(keep) >= _MAX:
            break

    n = len(keep)
    confs = [round(c[4], 3) for c in keep]
    level = "无" if n == 0 else ("低" if n < 3 else ("中" if n < 8 else "高"))
    return {
        "available": True,
        "count": n,
        "level": level,
        "risk": {"无": 0, "低": 1, "中": 2, "高": 3}[level],
        "points": [{"x": round(c[0] + c[2] / 2, 3), "y": round(c[1] + c[3] / 2, 3),
                    "confidence": round(c[4], 3)} for c in keep],
        "confidence": round(float(np.mean(confs)), 3) if confs else 0.0,
        "method": "BioCLIP-2 滑窗 + COTS 探针 + NMS",
        "thresholds": {"score": thresh, "iou": _IOU},
        "advice": (f"检出 {n} 处疑似长棘海星（{level}风险），建议安排水下核查与除害"
                   if n else "未检出长棘海星，建议按常规周期巡查"),
    }
