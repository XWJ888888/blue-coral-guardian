#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
scene_enhance.py —— 跨场景图像自适应增强（蓝珊珊瑚卫士）
============================================================
解决问题：同一株珊瑚在不同场景/光源/水质下颜色差异巨大，导致轻量视觉探针识别率下降：
  · 海水缸 / 珊瑚缸蓝色 LED（actinic）→ 画面偏深蓝，红色珊瑚发暗发紫
  · 绿光场景（绿光 LED / 藻华水体 / 部分潜水灯）→ 画面整体偏绿
  · 浑浊海域（悬浮泥沙、浮游藻）→ 灰霾、低对比、色彩被散射冲淡
  · 海区海上（强环境光 + 水体散射）→ 偏青绿、对比度低
  · 实验室 / 养殖池 / 育苗基地（白光或混光）→ 色温不稳、反光高光斑

核心创新（多版本集成识别）:
  enhance_variants(img) 一次返回【原图 + 增强图】多个候选。识别端对每张候选分别推理，
  再按"置信度 × 场景可信度"融合 top-3，避免"单次增强判断失误 → 全盘错"的风险。
  这正是应对"任何场景都能准确识别"的关键：与其赌一种增强参数，不如让多个视图投票。

增强原则（务必保留，防止误伤白化判据）：
  1. 保守：白平衡增益 clamp 在 [0.70, 1.45]；不做逐像素颜色重映射，只校正全局色偏。
  2. 中性图零改动：自然光/白光/白化标本图的色偏强度为 0 → 原样返回，MAD=0。
  3. 暖色保护：造礁珊瑚本身多棕褐暖色，暖偏极可能是"真色"，只在极强暖偏时轻度处理。
  4. 浑浊去霾保守：只做局部对比拉伸 + 极轻色彩回补，绝不"无中生有"造出珊瑚颜色。
  5. 可降级：任何异常返回原图；strength=0 原样返回（A/B 对照用）。
  纯 numpy + PIL 实现，不依赖 cv2，本地与服务器通用。

对外接口：
  enhance(img, strength=1.0)            -> (PIL.Image, meta)   单图增强（兼容旧调用）
  enhance_variants(img, strength=1.0)   -> list[(PIL.Image, meta)]  多版本候选（识别端集成用）
  scene_report(img)                     -> dict  只分析不处理（前端预览"检测到 XX 场景"）
"""
from __future__ import annotations
import numpy as np
from PIL import Image

_SCENE_LABEL = {
    "reef": "海区/水下自然光",
    "reef_turbid": "浑浊海域",
    "aquarium_blue": "海水缸蓝光",
    "aquarium_green": "绿光环境（绿光缸/藻华水体）",
    "aquarium_white": "水族箱白光/实验室",
    "pond": "养殖池/育苗基地",
    "unknown": "普通场景",
}


def _to_arr(img: Image.Image) -> np.ndarray:
    return np.asarray(img.convert("RGB")).astype(np.float32) / 255.0


def _to_img(arr: np.ndarray) -> Image.Image:
    return Image.fromarray((np.clip(arr, 0, 1) * 255).astype(np.uint8), "RGB")


def _sample(arr: np.ndarray, n: int = 200) -> np.ndarray:
    """降采样为 (m,3)，剔除极暗/极亮像素，用于稳健统计。"""
    s = arr[:: max(1, arr.shape[0] // n), :: max(1, arr.shape[1] // n)].reshape(-1, 3)
    lum = s.mean(axis=1)
    m = (lum > 0.06) & (lum < 0.97)
    if m.sum() < 50:
        m = np.ones(len(s), dtype=bool)
    return s[m]


def estimate_illuminant(arr: np.ndarray) -> tuple[np.ndarray, str, float]:
    """混合灰世界 + 白补丁估计光源 RGB 增益 → (gain[3], cast_label, cast_strength)。

    cast_strength ∈ [0,1]，0 = 中性（不处理）。识别绿光/蓝光/暖偏。
    """
    s = _sample(arr)
    if s.size == 0:
        return np.ones(3, np.float32), "中性/自然光", 0.0

    mean = s.mean(axis=0) + 1e-6
    gw = mean.mean() / mean                        # 灰世界增益
    hp = np.percentile(s, 97, axis=0) + 1e-6       # 白补丁（97 分位抗气泡高光）
    wp = hp.mean() / hp
    gain = np.clip(0.65 * gw + 0.35 * wp, 0.70, 1.45)

    g = gain  # g[0]=R 需要的增益, g[1]=G 需要的增益, g[2]=B 需要的增益
    rb = g[0] / g[2]        # 蓝偏指标：>1 表示需要补红压蓝
    # 绿偏：G 增益是三者中最小且明显偏低（说明绿光过强、需要压绿）
    g_ratio = g[1] / max(min(g[0], g[2]), 1e-6)   # <1 表示 G 需要比 R/B 压得更狠
    green_evidence = g_ratio < 0.90

    if green_evidence:
        strength = min(1.0, (1 - g_ratio) * 3.0)
        cast = "绿光（绿光LED/藻华水体）"
    elif rb > 1.16:
        cast, strength = "强蓝光/蓝绿光（海水缸 LED、深水）", min(1.0, (rb - 1) * 3.2)
    elif rb > 1.08:
        cast, strength = "轻度偏蓝（水族箱/水体散射）", min(1.0, (rb - 1) * 3.0)
    elif rb < 0.84:
        # 珊瑚真色多棕褐暖色：暖偏极可能是真色，极保守，减半强度、封顶 0.45
        cast, strength = "强暖偏（白炽灯/浅水黄化，保守）", min(0.45, (0.84 - rb) * 1.6)
    else:
        cast, strength = "中性/自然光", 0.0
    return gain.astype(np.float32), cast, float(strength)


def estimate_turbidity(arr: np.ndarray) -> float:
    """浑浊度 ∈[0,1]。

    浑浊的本质：悬浮颗粒把"暗部也抬高"（暗通道抬升）+ 全局对比被压缩 + 细节被抹平。
    关键防误判：白化珊瑚同样低饱和、低对比，但白化图是"高亮白"而非"均匀灰霾"——
    用暗通道亮度 + 白化豁免双重保护，确保白化标本图 turbidity≈0，绝不对白化图去霾。
    """
    try:
        s = _sample(arr, 160)
        if s.size == 0:
            return 0.0
        lum = s.mean(axis=1)
        spread = s.max(axis=1) - s.min(axis=1)             # 饱和度代理
        # 暗通道：每行最暗 10% 像素的亮度。浑浊图暗部被灰霾抬高（暗通道亮）
        dark = float(np.percentile(lum, 10))
        # 白化豁免：大面积高亮低饱和 = 白化珊瑚，不是浑浊
        white_frac = float(((lum > 0.62) & (spread < 0.18)).mean())
        if white_frac > 0.30:
            return 0.0                                     # 白化图 → 不判浑浊
        contrast = float(s.std())
        sat = float(spread.mean())
        # 浑浊证据：暗通道被抬高(dark>0.30) + 低对比 + 低饱和，三者同时成立
        d_hi = float(np.clip((dark - 0.28) / 0.20, 0, 1))
        c_low = float(np.clip((0.17 - contrast) / 0.14, 0, 1))
        s_low = float(np.clip((0.18 - sat) / 0.14, 0, 1))
        turb = d_hi * (0.5 * c_low + 0.5 * s_low)
        return float(np.clip(turb, 0, 1))
    except Exception:
        return 0.0


def classify_scene(arr: np.ndarray, gain: np.ndarray, turbidity: float = 0.0) -> str:
    """场景标签（仅展示用，不影响识别数值）。"""
    lum = float(arr.mean())
    rb = gain[0] / gain[2]
    g_ratio = gain[1] / max(min(gain[0], gain[2]), 1e-6)
    if turbidity >= 0.25:
        return "reef_turbid"
    if g_ratio < 0.90:
        return "aquarium_green"
    if rb > 1.12:
        return "aquarium_blue" if lum < 0.40 else "reef"
    if lum > 0.42 and 0.90 <= rb <= 1.12:
        return "aquarium_white"
    if lum < 0.22:
        return "reef"
    return "pond" if lum < 0.36 else "unknown"


def _local_contrast(arr: np.ndarray, amount: float = 0.20, k: int = 15) -> np.ndarray:
    """温和局部对比度（CLAHE 轻量近似，积分图盒式均值高通），只增强纹理细节。"""
    try:
        lum = arr.mean(axis=2, keepdims=True)
        pad = k // 2
        p = np.pad(lum, ((pad, pad), (pad, pad), (0, 0)), mode="edge")
        cs = np.cumsum(np.cumsum(p, axis=0), axis=1)
        local = cs[k:, k:] - cs[:-k, k:] - cs[k:, :-k] + cs[:-k, :-k]
        local = local / float(k * k)
        return np.clip(arr + amount * (lum - local), 0, 1)
    except Exception:
        return arr


def _dehaze_mild(arr: np.ndarray, turbidity: float) -> np.ndarray:
    """浑浊去霾的保守近似：暗通道估计大气光，按浑浊度做有限对比拉伸 + 色彩回补。"""
    try:
        if turbidity < 0.18:
            return arr
        s = _sample(arr, 160)
        atmos = np.percentile(s, 92, axis=0)           # 大气光/雾色（保守取 92 分位）
        atmos = np.clip(atmos, 0.25, 0.95)
        # 去雾公式的温和版：out = (I - A)/(1 - t) + A，t 限制避免过曝
        strength = float(np.clip(turbidity, 0, 1)) * 0.45   # 最多做 45% 的去霾量
        spread = np.clip(arr - atmos[None, None, :], -0.5, 0.5)
        out = arr + strength * spread * 1.8
        # 浑浊会冲淡色彩：按浑浊度轻微回补饱和度（相对灰均值拉开）
        gray = out.mean(axis=2, keepdims=True)
        out = gray + (out - gray) * (1.0 + 0.30 * strength)
        return np.clip(out, 0, 1)
    except Exception:
        return arr


def _build(arr: np.ndarray, gain: np.ndarray, cast_strength: float, turbidity: float,
           scene: str, strength: float) -> tuple[np.ndarray, dict]:
    """按给定参数生成增强图 + meta。"""
    blend = float(np.clip(cast_strength, 0, 1)) * float(np.clip(strength, 0, 1))
    out = arr.copy()
    # 1) 光源色偏校正（中性图 blend=0 → 完全不动）
    if blend > 0.001:
        eff_gain = 1.0 + (gain - 1.0) * blend
        out = out * eff_gain[None, None, :]
        out = np.clip(out, 0, 1) ** (0.95 + 0.05 * blend)   # 极轻暗部提亮

    # 2) 浑浊去霾（独立于色偏，浑浊图即使色偏中性也要处理）
    deb = 0.0
    if turbidity >= 0.18:
        deb = float(np.clip(turbidity, 0, 1)) * float(np.clip(strength, 0, 1))
        out = _dehaze_mild(out, deb)

    # 3) 局部对比度：缸内/浑浊场景稍强，自然光很弱
    if blend > 0.001 or deb > 0.001:
        camount = (0.15 if scene in ("aquarium_blue", "aquarium_green", "aquarium_white", "pond", "reef_turbid")
                   else 0.05) * float(np.clip(strength, 0, 1))
        out = _local_contrast(out, camount)

    meta = {
        "applied": (blend > 0.05) or (deb > 0.05),
        "scene": scene, "sceneLabel": _SCENE_LABEL.get(scene, scene),
        "cast": "—" if cast_strength <= 0 else "",
        "castStrength": round(float(cast_strength), 3),
        "turbidity": round(float(turbidity), 3),
        "gain": [round(float(1 + (g - 1) * blend), 3) for g in gain],
        "boost": round(float(deb), 3),
    }
    return np.clip(out, 0, 1), meta


def enhance(img: Image.Image, strength: float = 1.0) -> tuple[Image.Image, dict]:
    """单图增强（兼容旧调用）。中性/自然光图原样返回，零改动。"""
    meta = {"applied": False, "scene": "unknown", "sceneLabel": _SCENE_LABEL["unknown"],
            "cast": "—", "castStrength": 0.0, "turbidity": 0.0, "gain": [1, 1, 1], "boost": 0.0}
    try:
        if img is None or strength <= 0:
            return img, meta
        arr = _to_arr(img)
        gain, cast, cs = estimate_illuminant(arr)
        turb = estimate_turbidity(arr)
        scene = classify_scene(arr, gain, turb)
        # 强色偏优先于亮度：cast 明确是蓝/绿光（人工光源）时，即便画面偏亮也判为缸内，
        # 避免把蓝灯缸照片误标成 reef 而在闸门被当"水面作业"拦截。
        if cs >= 0.5 and "绿光" in cast:
            scene = "aquarium_green"
        elif cs >= 0.5 and ("蓝光" in cast or "蓝绿光" in cast):
            scene = "aquarium_blue"
        if cs <= 0.001 and turb < 0.18:
            # 中性 + 清澈：原样返回，杜绝误伤白化判据
            meta.update({"scene": scene, "sceneLabel": _SCENE_LABEL.get(scene, scene),
                         "cast": "中性/自然光", "castStrength": 0.0, "turbidity": round(turb, 3)})
            return img, meta
        out, meta = _build(arr, gain, cs, turb, scene, strength)
        meta["cast"] = cast if cs > 0.001 else "中性/自然光"
        return _to_img(out), meta
    except Exception:
        return img, meta


def enhance_variants(img: Image.Image, strength: float = 1.0) -> list[tuple[Image.Image, dict, float]]:
    """多版本集成识别：返回 [(图, meta, 权重), ...]。

    创新点：对同一张图，用不同保守强度生成多个视图。识别端对每个视图推理后按权重融合，
    相当于"多场景假设投票"，显著提升跨光源/跨水质的识别稳定性，且不依赖单次增强判断正确。
    权重设计：原图 0.5（保留原始纹理，最可信），标准增强 0.5；浑浊/强色偏时增强权重上调。
    """
    base_meta = {"scene": "unknown", "sceneLabel": "原始图", "cast": "原始未处理",
                 "applied": False, "gain": [1, 1, 1], "turbidity": 0.0}
    try:
        arr = _to_arr(img)
        gain, cast, cs = estimate_illuminant(arr)
        turb = estimate_turbidity(arr)
        scene = classify_scene(arr, gain, turb)
        base_meta = {"scene": scene, "sceneLabel": _SCENE_LABEL.get(scene, scene) + "·原图",
                     "cast": "原始未处理", "applied": False, "gain": [1, 1, 1],
                     "turbidity": round(turb, 3)}
        variants = [(img, base_meta, 0.5)]

        if cs > 0.02 or turb > 0.15:
            # 标准增强
            s_out, s_meta = _build(arr, gain, cs, turb, scene, strength)
            s_meta["cast"] = cast if cs > 0.001 else "中性/自然光"
            s_meta["variant"] = "standard"
            w = 0.5
            variants.append((_to_img(s_out), s_meta, w))
            # 强色偏/强浑浊：再加一档"半强度"，形成三视图投票，避免过校正风险
            if cs > 0.45 or turb > 0.5:
                h_out, h_meta = _build(arr, gain, cs, turb, scene, strength * 0.5)
                h_meta["variant"] = "half"
                h_meta["cast"] = cast
                variants.append((_to_img(h_out), h_meta, 0.25))
        return variants
    except Exception:
        return [(img, base_meta, 1.0)]


def scene_report(img: Image.Image) -> dict:
    """只分析场景，不处理图像（前端预览"检测到海水缸蓝光/浑浊海域"用）。"""
    try:
        arr = _to_arr(img)
        gain, cast, cs = estimate_illuminant(arr)
        turb = estimate_turbidity(arr)
        scene = classify_scene(arr, gain, turb)
        if cs >= 0.5 and "绿光" in cast:
            scene = "aquarium_green"
        elif cs >= 0.5 and ("蓝光" in cast or "蓝绿光" in cast):
            scene = "aquarium_blue"
        return {"scene": scene, "sceneLabel": _SCENE_LABEL.get(scene, scene),
                "cast": cast, "castStrength": round(cs, 3), "turbidity": round(turb, 3),
                "needsEnhance": bool(cs > 0.02 or turb > 0.15)}
    except Exception:
        return {"scene": "unknown", "sceneLabel": "普通场景", "needsEnhance": False}


if __name__ == "__main__":
    import sys
    p = sys.argv[1] if len(sys.argv) > 1 else None
    if p:
        im = Image.open(p).convert("RGB")
        print("report:", scene_report(im))
        out, m = enhance(im)
        out.save(p.rsplit(".", 1)[0] + "_enhanced.jpg", quality=92)
        print("enhance meta:", m)
