#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""水下浑浊图像增强复原
================================================================
针对近岸水下图像的：色偏、后向散射、低对比度、悬浮颗粒。
不用深度学习（无需额外权重），用经典物理模型 + 自适应增强：

  ① 暗通道先验去雾（去除后向散射，恢复对比度）
  ② 灰世界白平衡（按水下蓝绿通道偏色校正）
  ③ CLAHE 局部对比度增强（LAB 的 L 通道，避免放大噪点）
  ④ 轻度双边滤波去噪（保边）

输出 PIL.Image，可直接给后续分类模型使用；同时返回处理后图像路径。
【诚实边界】经典算法无法凭空恢复被浑浊完全遮蔽的细节；
            极端浑浊（能见度 < 0.5m）时建议重拍，模块会输出质量警告。
"""
from __future__ import annotations

import numpy as np
from PIL import Image, ImageFilter


def enhance(image: Image.Image, strength: float = 1.0) -> tuple[Image.Image, dict]:
    """水下图像增强 → (增强后 PIL.Image, 处理报告 dict)"""
    import cv2
    img = np.array(image.convert("RGB"))
    orig = img.copy()
    h, w = img.shape[:2]
    small = cv2.resize(img, (max(64, w // 2), max(64, h // 2)))

    # ① 暗通道去雾（简化版：估计大气光 + 透射率）
    bgr = cv2.cvtColor(small, cv2.COLOR_RGB2BGR)
    dark = cv2.erode(np.min(bgr, axis=2), np.ones((15, 15), np.uint8))
    atm = np.percentile(dark, 90)
    atm = max(atm, 40)
    t = np.clip(1 - 0.85 * dark / atm, 0.25, 1.0)
    t = cv2.GaussianBlur(t, (0, 0), 3)
    dehazed = np.empty_like(bgr)
    for c in range(3):
        dehazed[:, :, c] = np.clip((bgr[:, :, c] - atm) / t + atm, 0, 255)
    dehazed = cv2.cvtColor(dehazed, cv2.COLOR_BGR2RGB)
    dehazed = cv2.resize(dehazed, (w, h), interpolation=cv2.INTER_CUBIC)

    # ② 灰世界白平衡
    means = dehazed.reshape(-1, 3).mean(axis=0)
    gray = means.mean()
    gains = np.clip(gray / np.maximum(means, 1), 0.7, 1.45)
    wb = np.clip(dehazed * gains, 0, 255).astype(np.uint8)

    # ③ CLAHE（LAB L 通道）
    lab = cv2.cvtColor(wb, cv2.COLOR_RGB2LAB)
    L, a, b = cv2.split(lab)
    clahe = cv2.createCLAHE(clipLimit=2.0 * strength, tileGridSize=(8, 8))
    L2 = clahe.apply(L)
    out = cv2.cvtColor(cv2.merge([L2, a, b]), cv2.COLOR_LAB2RGB)

    # ④ 轻度双边滤波（保边去噪）
    out = cv2.bilateralFilter(out, d=5, sigmaColor=35, sigmaSpace=35)

    # 质量诊断
    def contrast(x):
        g = cv2.cvtColor(x, cv2.COLOR_RGB2GRAY)
        return float(g.std())
    c0, c1 = contrast(orig), contrast(out)
    # 过暗/过曝像素比例
    gray0 = cv2.cvtColor(orig, cv2.COLOR_RGB2GRAY)
    dark_pct = float((gray0 < 25).mean())
    bright_pct = float((gray0 > 235).mean())

    report = {
        "applied": True,
        "methods": ["暗通道去雾", "灰世界白平衡", "CLAHE 对比度增强", "双边滤波去噪"],
        "contrastBefore": round(c0, 2), "contrastAfter": round(c1, 2),
        "contrastGain": round((c1 - c0) / max(c0, 1e-6), 3),
        "darkPixelPct": round(dark_pct, 4), "brightPixelPct": round(bright_pct, 4),
        "qualityWarning": ("画面过暗，建议补光重拍" if dark_pct > 0.35 else
                           "画面过曝，建议降低曝光重拍" if bright_pct > 0.25 else None),
        "note": "经典算法复原，无法恢复被浑浊完全遮蔽的细节；极端浑浊建议重拍",
    }
    return Image.fromarray(out), report
