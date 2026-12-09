#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""补齐 BioCLIP-2 权重中缺失的视觉塔字节。

背景：早前的一次断点续传把 1.2GB 的视觉塔区域写成了全零（稀疏文件），
导致 encode_image 输出恒为 0 向量，种级识别置信度退化为 NaN。
文本塔完整、视觉塔缺失，因此按 safetensors header 里 visual.* 的
data_offsets 精确计算缺失区间，用 HTTP Range 分块并发补齐，
可断点续跑（已完成的分块记在 .done 文件里）。
"""
from __future__ import annotations

import argparse
import json
import os
import struct
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

import requests

URL = "https://hf-mirror.com/imageomics/bioclip-2/resolve/main/open_clip_model.safetensors"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TARGET = os.path.join(ROOT, "..", "MODELS", "bioclip-2", "open_clip_model.safetensors")


def layout(path: str):
    with open(path, "rb") as f:
        n = struct.unpack("<Q", f.read(8))[0]
        header = json.loads(f.read(n))
    base = 8 + n
    vis = [v["data_offsets"] for k, v in header.items()
           if k.startswith("visual.") and k != "__metadata__"]
    if not vis:
        raise SystemExit("header 中没有 visual.* 张量")
    start = base + min(a for a, _ in vis)
    end = base + max(b for _, b in vis)
    return start, end, header


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--file", default=TARGET)
    ap.add_argument("--chunk-mb", type=int, default=2)
    ap.add_argument("--workers", type=int, default=16)
    ap.add_argument("--source", default=URL)
    args = ap.parse_args()

    path = os.path.abspath(args.file)
    start, end, _ = layout(path)
    size = os.path.getsize(path)
    end = min(end, size)
    done_file = path + ".done"
    done = set()
    if os.path.exists(done_file):
        done = {int(x) for x in open(done_file).read().split() if x.strip()}
    chunk = args.chunk_mb * 1024 * 1024
    tasks = [(a, min(a + chunk, end)) for a in range(start, end, chunk)]
    todo = [(i, a, b) for i, (a, b) in enumerate(tasks) if i not in done]
    total_mb = sum(b - a for _, a, b in todo) / 1e6
    print(f"[bioclip] 缺失区间 {start}-{end} ({(end-start)/1e9:.2f}GB)，"
          f"待补 {len(todo)}/{len(tasks)} 块 ≈ {total_mb:.0f}MB", flush=True)
    if not todo:
        return 0

    session_local = {}

    def worker(item):
        idx, a, b = item
        s = session_local.setdefault(idx % args.workers, requests.Session())
        for attempt in range(4):
            try:
                r = s.get(args.source, headers={"Range": f"bytes={a}-{b-1}"}, timeout=180)
                if r.status_code == 206 and len(r.content) == (b - a):
                    return idx, a, r.content
            except Exception:
                pass
            time.sleep(1 + attempt)
        return idx, a, None

    t0 = time.time()
    ok = 0
    got = 0
    with open(path, "r+b") as f, open(done_file, "a") as dl:
        with ThreadPoolExecutor(args.workers) as ex:
            futs = [ex.submit(worker, t) for t in todo]
            for fu in as_completed(futs):
                idx, a, data = fu.result()
                if data is None:
                    continue
                f.seek(a)
                f.write(data)
                f.flush()
                dl.write(f"{idx}\n")
                dl.flush()
                ok += 1
                got += len(data)
                if ok % 20 == 0 or ok == len(todo):
                    sp = got / max(time.time() - t0, 1e-6) / 1e6
                    eta = (total_mb - got / 1e6) / max(sp, 1e-6) / 60
                    print(f"[bioclip] {ok}/{len(todo)} {got/1e6:.0f}MB "
                          f"{sp:.2f}MB/s 剩余≈{eta:.0f}min", flush=True)
    print(f"[bioclip] 完成 {ok}/{len(todo)}，用时 {time.time()-t0:.0f}s", flush=True)
    return 0 if ok == len(todo) else 1


if __name__ == "__main__":
    sys.exit(main())
