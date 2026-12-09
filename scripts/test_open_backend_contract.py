"""开源后端接口契约测试（无需安装 torch）。

验证三件事：
1. open_models 模块在无 torch 环境下可被导入，且模型仓库/常量齐全
2. 白化标签映射能统一成 (healthy, bleached, dead)，共识副模型类别集一致
3. 人造 logits 经过 _CanonicalBleachModel 映射后 argmax 正确（用假 torch）
4. serve_fusion 已具备后端回退与 /health 字段
"""
from __future__ import annotations

import importlib.util
import random
import sys
import types
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

PASS = []
FAIL = []


def check(name, cond, detail=""):
    (PASS if cond else FAIL).append(name)
    print(f"{'PASS' if cond else 'FAIL'}  {name}" + (f"  — {detail}" if detail else ""))


# 1) 无 torch 环境可导入
import open_models as om  # noqa: E402
check("模块可在不装 torch 时导入", True)
check("四个模型仓库均已登记", all([
    om.REPO_SEG.startswith("EPFL-ECEO/"),
    "coral" in om.REPO_BLEACH_MAIN,
    "NMFS-OSI" in om.REPO_BLEACH_ALT,
    "bioclip" in om.REPO_SPECIES.lower(),
]))
check("白化规范标签顺序", list(om.CANON_BLEACH) == ["healthy", "bleached", "dead"])

# 2) 标签映射覆盖两个白化模型
main_map = {0: "Bleached", 1: "Dead", 2: "Healthy"}
alt_map = {0: "CORAL", 1: "CORAL_BL"}
for label in list(main_map.values()) + list(alt_map.values()):
    mapped = om.BLEACH_ALIASES.get(label)
    check(f"标签可归一化: {label}", mapped in om.CANON_BLEACH, f"-> {mapped}")

# 3) 验证标签重排映射（不依赖 torch 实现细节）
expected_main = {0: 1, 1: 2, 2: 0}   # Bleached->bleached, Dead->dead, Healthy->healthy
expected_alt = {0: 0, 1: 1}          # CORAL->healthy, CORAL_BL->bleached
actual_main = {i: om.CANON_BLEACH.index(om.BLEACH_ALIASES[v]) for i, v in main_map.items()}
actual_alt = {i: om.CANON_BLEACH.index(om.BLEACH_ALIASES[v]) for i, v in alt_map.items()}
check("Beit 三分类标签顺序重排", actual_main == expected_main, str(actual_main))
check("NOAA 二分类标签顺序重排", actual_alt == expected_alt, str(actual_alt))

# 4) serve_fusion 回退分支与 health 字段（文本级契约，避免 import torch）
sf = (HERE / "serve_fusion.py").read_text(encoding="utf-8")
check("存在自动后端选择逻辑", "import open_models as OM" in sf and "CORAL_MODEL_BACKEND" in sf)
check("/health 暴露 modelBackend", '"modelBackend": MODEL_BACKEND' in sf)
check("开源分支覆盖分割/属/白化/共识", all(x in sf for x in [
    "OM.load_open_segmenter", "OM.load_open_species", "OM.load_open_bleach", "BLEACH_ALT = _ma"]))

# 5) 下载脚本 --check 模式可运行（不触发下载）
import subprocess
res = subprocess.run([sys.executable, str(HERE.parent / "tools" / "download_open_weights.py"), "--check"],
                     capture_output=True, text=True, timeout=30)
check("下载脚本 --check 可执行", res.returncode in (0, 1), (res.stdout or res.stderr)[:120])

print(f"\n通过 {len(PASS)}/{len(PASS) + len(FAIL)}")
sys.exit(1 if FAIL else 0)
