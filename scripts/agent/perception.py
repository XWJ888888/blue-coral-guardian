#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
agent.perception —— ① 感知接入与数据预处理
=============================================
三条接入通道，全部落在后台，不改动 APP 前端：

  · `ingest_image(bytes, meta)`   —— APP 原有手动上传 / 水下摄像头定时抓拍
  · `ingest_video(bytes|path)`    —— 水下摄像头视频流抽帧 → 自动挑最清晰帧
  · `ingest_sensor(payload)`      —— 水下传感器时序（海温 / DHW / 盐度 / pH / 浊度 / 溶解氧）

统一产物（标准化多模态数据）：
  {
    "obsId", "pointId", "kind": image|video_frame|sensor,
    "ts", "lat", "lon",        # 统一绑定：点位编号 + 时间戳 + 经纬度
    "image": PIL.Image,        # 仅图像类
    "quality": {...},          # 拍摄质量 / 数据完整性
    "series": [...],           # 仅传感器类：清洗后的时序
    "features": {...},         # 时序特征（均值/极值/趋势/异常点）
    "issues": [...]            # 脏数据清洗记录（可追溯）
  }

清洗规则（可追溯，不静默丢数据）：
  · 时间戳：统一 ISO8601，缺时区按本地时间处理，去重保留后到值
  · 物理范围：海温 [-2, 40]℃、盐度 [0, 45]、pH [6.5, 9.5]、DHW [0, 40]°C-weeks
  · 异常值：滑动中位数 + MAD（Hampel）判别，标注为 outlier 而非直接删除
  · 缺测：标记 gap，供 ⑥ 气候韧性计算时降低置信度
"""
from __future__ import annotations

import io
import math
import os
import re
import tempfile
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Iterable

from PIL import Image, ImageOps

MAX_SIDE = int(os.environ.get("CORAL_MAX_SIDE", 1600))

SENSOR_RANGES = {
    "sst": (-2.0, 40.0), "temperature": (-2.0, 40.0),
    "dhw": (0.0, 40.0), "baa": (0.0, 5.0),
    "salinity": (0.0, 45.0), "ph": (6.5, 9.5),
    "turbidity": (0.0, 500.0), "do": (0.0, 20.0), "oxygen": (0.0, 20.0),
    "depth": (0.0, 200.0),
}
UNIT_HINTS = {"sst": "℃", "temperature": "℃", "dhw": "°C-weeks", "salinity": "PSU",
              "ph": "", "turbidity": "NTU", "do": "mg/L", "oxygen": "mg/L", "depth": "m"}


# ---------------------------------------------------------------- 图像
def _laplacian_var(gray: Image.Image) -> float:
    """拉普拉斯方差 → 清晰度（无需 numpy 依赖过重实现，采样 256 宽）。"""
    import numpy as np
    g = gray.resize((256, int(256 * gray.size[1] / max(gray.size[0], 1)) or 1))
    a = np.asarray(g, dtype="float32")
    if a.shape[0] < 3 or a.shape[1] < 3:
        return 0.0
    k = (a[:-2, 1:-1] + a[2:, 1:-1] + a[1:-1, :-2] + a[1:-1, 2:]
         - 4 * a[1:-1, 1:-1])
    return float(k.var())


def quality(image: Image.Image) -> dict:
    """拍摄质量闸门：对比度 + 清晰度 + 亮度 + 色偏（水下蓝绿偏移）。"""
    import numpy as np
    g = image.convert("L")
    a = np.asarray(g, dtype="float32")
    contrast = float(a.std())
    sharp = _laplacian_var(g)
    mean = float(a.mean())
    rgb = np.asarray(image.convert("RGB"), dtype="float32").reshape(-1, 3).mean(0)
    rg = float(rgb[0] / max(rgb[1], 1e-6))
    issues = []
    level = "good"
    if contrast < 18:
        issues.append("对比度偏低（水体浑浊或曝光不足）")
        level = "warn"
    if sharp < 45:
        issues.append("画面偏糊（对焦不准或水流抖动）")
        level = "warn"
    if mean < 35:
        issues.append("亮度过低")
        level = "warn"
    if mean > 225:
        issues.append("过曝")
        level = "warn"
    if level == "warn" and (contrast < 12 or sharp < 20):
        level = "poor"
    return {"level": level, "usable": level != "poor", "contrast": round(contrast, 1),
            "sharpness": round(sharp, 1), "brightness": round(mean, 1),
            "rgRatio": round(rg, 3), "issues": issues,
            "thresholds": {"contrast": 18, "sharpness": 45}}


def ingest_image(data: bytes, meta: dict | None = None) -> dict:
    meta = dict(meta or {})
    img = Image.open(io.BytesIO(data))
    img = ImageOps.exif_transpose(img).convert("RGB")
    if max(img.size) > MAX_SIDE:
        r = MAX_SIDE / max(img.size)
        img = img.resize((int(img.size[0] * r), int(img.size[1] * r)), Image.LANCZOS)
    q = quality(img)
    return {
        "kind": "image", "image": img, "ts": meta.get("ts") or datetime.now().isoformat(timespec="seconds"),
        "lat": meta.get("lat"), "lon": meta.get("lon"), "pointId": meta.get("pointId"),
        "source": meta.get("source") or "app_upload",
        "quality": q,
        "issues": list(q.get("issues") or []),
        "bytes": len(data), "size": img.size,
        "exif": {k: str(v) for k, v in (img.getexif() or {}).items() if k in (271, 272, 274, 306)} if hasattr(img, "getexif") else {},
    }


def frames_from_video(src: bytes | str, max_frames: int = 12, every_sec: float = 0.0) -> list[Image.Image]:
    """视频抽帧：优先 OpenCV；无 cv2 时尝试 ffmpeg。返回 RGB 帧列表。"""
    try:
        import cv2
    except ImportError:
        cv2 = None
    tmp = None
    path = src
    if isinstance(src, (bytes, bytearray)):
        fd, tmp = tempfile.mkstemp(suffix=".mp4")
        with os.fdopen(fd, "wb") as f:
            f.write(src)
        path = tmp
    frames: list[Image.Image] = []
    try:
        if cv2 is not None:
            cap = cv2.VideoCapture(str(path))
            total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
            fps = cap.get(cv2.CAP_PROP_FPS) or 25
            step = max(int(total / max_frames), 1) if total else max(int(fps * (every_sec or 1)), 1)
            i = 0
            while len(frames) < max_frames:
                ok, fr = cap.read()
                if not ok:
                    break
                if i % step == 0:
                    frames.append(Image.fromarray(cv2.cvtColor(fr, cv2.COLOR_BGR2RGB)))
                i += 1
            cap.release()
        else:
            import subprocess
            outdir = tempfile.mkdtemp()
            subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-vf",
                            f"fps=1/{max(every_sec, 1)}", f"{outdir}/f_%03d.jpg"],
                           check=True, timeout=120)
            for f in sorted(Path(outdir).glob("f_*.jpg"))[:max_frames]:
                frames.append(Image.open(f).convert("RGB"))
    finally:
        if tmp and os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass
    return frames


def pick_best_frame(frames: list[Image.Image], coral_ratio_fn=None) -> tuple[Image.Image | None, list[dict]]:
    """在多帧里挑最适合作识别的一帧：清晰度/对比度为主，可选珊瑚像素占比加权。"""
    scored = []
    for i, fr in enumerate(frames):
        q = quality(fr)
        s = 0.55 * min(q["sharpness"] / 120.0, 1.0) + 0.25 * min(q["contrast"] / 45.0, 1.0) \
            + 0.20 * (1.0 if q["brightness"] > 50 else 0.4)
        if coral_ratio_fn:
            try:
                s += 0.5 * float(coral_ratio_fn(fr))
            except Exception:
                pass
        scored.append({"index": i, "score": round(s, 3), "quality": q})
    if not scored:
        return None, []
    best = max(scored, key=lambda x: x["score"])
    return frames[best["index"]], scored


def ingest_video(src: bytes | str, meta: dict | None = None, coral_ratio_fn=None) -> dict:
    meta = dict(meta or {})
    frames = frames_from_video(src, max_frames=int(meta.get("maxFrames") or 12))
    best, scored = pick_best_frame(frames, coral_ratio_fn)
    if best is None:
        return {"kind": "video_frame", "image": None, "frames": 0, "quality": {"level": "poor", "usable": False},
                "issues": ["未能从视频中解码出任何帧"], "ts": datetime.now().isoformat(timespec="seconds"),
                "lat": meta.get("lat"), "lon": meta.get("lon"), "pointId": meta.get("pointId"),
                "source": meta.get("source") or "camera_stream"}
    q = quality(best)
    return {"kind": "video_frame", "image": best, "frames": len(frames), "frameScores": scored,
            "ts": meta.get("ts") or datetime.now().isoformat(timespec="seconds"),
            "lat": meta.get("lat"), "lon": meta.get("lon"), "pointId": meta.get("pointId"),
            "source": meta.get("source") or "camera_stream",
            "quality": q, "issues": list(q.get("issues") or [])}


# ---------------------------------------------------------------- 传感器时序
_TS_KEYS = ("ts", "time", "timestamp", "datetime", "date", "采样时间", "时间")


def _parse_ts(v) -> datetime | None:
    if isinstance(v, (int, float)):
        return datetime.fromtimestamp(v / (1000 if v > 1e11 else 1))
    s = str(v).strip().replace("/", "-")
    for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(s[:19], fmt)
        except ValueError:
            continue
    try:
        return datetime.fromisoformat(s)
    except Exception:
        return None


def _median(xs: list[float]) -> float:
    s = sorted(xs)
    n = len(s)
    return s[n // 2] if n % 2 else (s[n // 2 - 1] + s[n // 2]) / 2


def _hampel_flags(vals: list[float], k: float = 3.5) -> list[bool]:
    """滑动中位数 + MAD 异常判别（窗口 5）。返回 True=异常。"""
    if len(vals) < 5:
        return [False] * len(vals)
    flags = []
    for i, v in enumerate(vals):
        w = vals[max(0, i - 2): i + 3]
        med = _median(w)
        mad = _median([abs(x - med) for x in w]) or 1e-6
        flags.append(abs(v - med) > k * 1.4826 * mad)
    return flags


def ingest_sensor(payload: dict) -> dict:
    """时序环境数据清洗 + 特征提取。

    payload: {"pointId","readings":[{"ts","sst","dhw","salinity","ph",...}]}
             也支持下压平的单点读数（无 ts 则取当前时间）。
    """
    raw = payload.get("readings") or payload.get("data") or payload.get("series") or []
    if isinstance(raw, dict):
        raw = [raw]
    if not raw and any(k in payload for k in SENSOR_RANGES):
        raw = [payload]
    issues: list[str] = []
    recs: dict[datetime, dict] = {}
    for item in raw:
        if not isinstance(item, dict):
            continue
        ts = None
        for k in _TS_KEYS:
            if k in item:
                ts = _parse_ts(item[k])
                if ts:
                    break
        ts = ts or datetime.now()
        clean = {}
        for k, v in item.items():
            lk = str(k).lower().strip()
            if lk in _TS_KEYS or lk in ("pointid", "point_id", "lat", "lon", "site"):
                continue
            try:
                fv = float(v)
            except (TypeError, ValueError):
                continue
            if fv != fv:            # NaN
                continue
            lo, hi = SENSOR_RANGES.get(lk, (-1e9, 1e9))
            if not (lo <= fv <= hi):
                issues.append(f"{ts:%Y-%m-%d %H:%M} {lk}={fv} 超出物理范围 [{lo},{hi}]，已置缺测")
                continue
            clean[lk] = fv
        if not clean:
            continue
        if ts in recs:
            recs[ts].update(clean)
            issues.append(f"{ts:%Y-%m-%d %H:%M} 时间戳重复，保留后到值")
        else:
            recs[ts] = clean

    series = [{"ts": ts.isoformat(timespec="minutes"), **vals} for ts, vals in sorted(recs.items())]
    # 异常点标注（不删，标记后可追溯）
    all_keys = sorted({k for r in series for k in r if k != "ts"})
    for k in all_keys:
        vals = [r.get(k) for r in series]
        idx = [i for i, v in enumerate(vals) if v is not None]
        if len(idx) < 5:
            continue
        flags = _hampel_flags([vals[i] for i in idx])
        for j, i in enumerate(idx):
            if flags[j]:
                series[i][f"{k}_outlier"] = True
                issues.append(f"{series[i]['ts']} {k}={vals[i]} 判为异常点（Hampel）")

    features = {}
    for k in all_keys:
        vals = [r[k] for r in series if k in r and not r.get(f"{k}_outlier")]
        if not vals:
            continue
        n = len(vals)
        slope = None
        if n >= 3:
            xs = list(range(n))
            mx, my = sum(xs) / n, sum(vals) / n
            den = sum((x - mx) ** 2 for x in xs)
            slope = round(sum((x - mx) * (y - my) for x, y in zip(xs, vals)) / den, 4) if den else None
        features[k] = {
            "unit": UNIT_HINTS.get(k, ""), "n": n,
            "mean": round(sum(vals) / n, 3), "min": round(min(vals), 3), "max": round(max(vals), 3),
            "std": round(math.sqrt(sum((v - sum(vals) / n) ** 2 for v in vals) / n), 3),
            "slopePerSample": slope,
            "outliers": sum(1 for r in series if r.get(f"{k}_outlier")),
        }
    # 缺测体检
    if series:
        t0 = _parse_ts(series[0]["ts"]); t1 = _parse_ts(series[-1]["ts"])
        if t0 and t1:
            span_h = (t1 - t0).total_seconds() / 3600
            features["_coverage"] = {"from": series[0]["ts"], "to": series[-1]["ts"],
                                     "spanHours": round(span_h, 1), "samples": len(series)}
            if span_h > 0:
                # 期望点数按**实际采样间隔中位数**推断（不同传感器 5 min / 1 h / 1 d 不等）
                ts_list = [_parse_ts(r["ts"]) for r in series]
                deltas = [(b - a).total_seconds() / 3600 for a, b in zip(ts_list, ts_list[1:])
                          if a and b and (b - a).total_seconds() > 0]
                step_h = _median(deltas) if deltas else max(span_h / max(len(series) - 1, 1), 1e-3)
                expected = max(int(span_h / max(step_h, 1e-3)) + 1, 1)
                ratio = min(len(series) / expected, 1.0)
                features["_coverage"]["completeness"] = round(ratio, 3)
                if ratio < 0.8:
                    issues.append(f"时序完整度仅 {ratio:.0%}，气候韧性置信度下调")
    # DHW 缺失但海温足够时，给出提示（不臆造 DHW：需要 MMM 基准）
    if "dhw" not in features and "sst" in features:
        issues.append("缺少 DHW 观测：可由 NOAA CRW 卫星产品补齐（/agent/v2/thermal 接口）")

    qlevel = "good" if len(issues) <= 1 else ("warn" if len(issues) <= 3 else "poor")
    return {
        "kind": "sensor", "ts": datetime.now().isoformat(timespec="seconds"),
        "lat": payload.get("lat"), "lon": payload.get("lon"), "pointId": payload.get("pointId"),
        "source": payload.get("source") or "sensor_gateway",
        "series": series, "features": {k: v for k, v in features.items() if not k.startswith("_")},
        "coverage": features.get("_coverage"),
        "quality": {"level": qlevel, "usable": True, "issues": issues},
        "issues": issues,
        "intervalHours": payload.get("intervalHours"),
    }


# ---------------------------------------------------------------- 定时抓拍目录轮询
def poll_camera_dir(directory: str | Path, since_ts: float | None = None,
                    patterns: Iterable[str] = ("*.jpg", "*.jpeg", "*.png")) -> list[Path]:
    """模拟「后台定时轮询拉取硬件数据」：返回目录中新的抓拍文件（按时间升序）。"""
    d = Path(directory)
    if not d.exists():
        return []
    since = since_ts or 0.0
    files = []
    for pat in patterns:
        files += list(d.glob(pat))
    files = [f for f in files if f.stat().st_mtime > since]
    files.sort(key=lambda f: f.stat().st_mtime)
    return files
