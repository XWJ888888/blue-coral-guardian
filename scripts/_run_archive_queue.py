# -*- coding: utf-8 -*-
"""南海 NOAA 42 年档案批量抓取 runner：顺序跑，断点续跑，完成后打包提示"""
import subprocess
import sys
import time
from pathlib import Path

SCRIPT = Path(__file__).with_name("build_archive_regions.py")
# 优先级：南海核心礁区在前，三角区在后
QUEUE = ["beibu", "yongshu", "nansha_central",   # 2026-12-05 补齐三处真空区域
         "huangyan", "meiji", "dongsha", "xuande", "hainan", "lile", "wana",
         "xisha", "palau", "bunaken", "rajaampat", "kimbe", "solomon"]

for i, region in enumerate(QUEUE, 1):
    t0 = time.time()
    print(f"\n===== [{i}/{len(QUEUE)}] {region} 开始 {time.strftime('%H:%M:%S')} =====", flush=True)
    r = subprocess.run([sys.executable, str(SCRIPT), "--region", region],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    tail = (r.stdout or "").strip().splitlines()[-3:] if r.stdout else []
    for line in tail:
        print("  |", line, flush=True)
    if r.returncode != 0:
        print("  [err]", (r.stderr or "")[-300:], flush=True)
    print(f"===== {region} 结束 用时 {(time.time()-t0)/60:.1f} 分钟 =====", flush=True)

print("\n[ALL DONE] 全部区域完成", flush=True)
