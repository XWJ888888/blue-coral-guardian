"""下载开源替代模型权重（走 hf-mirror，国内可达）。

原交付包的 weights/ Release 已 404；本脚本从公开模型仓库取回等价/更优权重，
放到 D 盘（默认 D:/coral-open-weights，规避 C 盘空间不足）。

用法（在项目 ai-service/ 目录执行）：
    python tools/download_open_weights.py --check          # 只检查，不下载
    python tools/download_open_weights.py                  # 下载缺失项
    python tools/download_open_weights.py --target E:/coral-models
    python tools/download_open_weights.py --only seg       # seg|bleach|species
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.request
from pathlib import Path

# 与 scripts/open_models.py 保持一致
SPECS = {
    "seg": {
        "repo": "EPFL-ECEO/segformer-b2-finetuned-coralscapes-1024-1024",
        "files": ["config.json", "preprocessor_config.json", "model.safetensors"],
        "desc": "覆盖率分割 SegFormer-B2（Coralscapes，与原项目同款）",
    },
    "bleach": {
        "repo": "shahukareem/coral-classification",
        "files": ["config.json", "preprocessor_config.json", "pytorch_model.bin"],
        "desc": "白化主模型 Beit 三分类（94.9% 验证准确率）",
    },
    "bleach_alt": {
        "repo": "NMFS-OSI/noaa-esd-coral-bleaching-vit-classifier-v1",
        "files": ["config.json", "preprocessor_config.json", "model.safetensors"],
        "desc": "NOAA 官方白化 ViT（85% 测试准确率，共识副模型）",
    },
    "species": {
        "repo": "imageomics/bioclip-2",
        "files": ["open_clip_config.json", "open_clip_model.safetensors",
                  "tokenizer.json", "special_tokens_map.json", "merges.txt", "vocab.json"],
        "desc": "BioCLIP 2 / ViT-L-14（与本地探针 768 维一致，零样本 34 属识别）",
    },
}


def target_dir(only: str, root: Path) -> Path:
    return root / SPECS[only]["repo"].replace("/", "__")


def check_one(only: str, root: Path) -> tuple[bool, str]:
    spec = SPECS[only]
    d = target_dir(only, root)
    missing = [f for f in spec["files"] if not (d / f).exists()]
    if missing:
        return False, f"缺 {', '.join(missing)}"
    size = sum((d / f).stat().st_size for f in spec["files"]) / 1024 / 1024
    return True, f"{size:.1f} MB"


def fetch(only: str, root: Path, mirror: str) -> int:
    spec = SPECS[only]
    d = target_dir(only, root)
    d.mkdir(parents=True, exist_ok=True)
    try:
        from huggingface_hub import hf_hub_download
    except ImportError:
        print("缺少 huggingface_hub，请先：python -m pip install -r requirements-open.txt")
        return 1
    os.environ["HF_ENDPOINT"] = mirror
    for f in spec["files"]:
        if (d / f).exists():
            print(f"  跳过已存在 {f}")
            continue
        print(f"  → {spec['repo']} / {f}")
        try:
            hf_hub_download(repo_id=spec["repo"], filename=f, local_dir=str(d),
                            endpoint=mirror)
        except Exception as e:
            print(f"  ❌ {f}: {type(e).__name__}: {e}")
            return 1
    # 给分割模型补 id2label.json（EPFL 权重的 config 里只有数字 id）
    if only == "seg":
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
        from coralscapes_labels import ID2LABEL
        (d / "id2label.json").write_text(
            json.dumps({str(k): v for k, v in ID2LABEL.items()}, ensure_ascii=False, indent=2),
            encoding="utf-8")
        print("  已生成 id2label.json（39 类）")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="下载开源替代模型权重到 D 盘")
    ap.add_argument("--check", action="store_true", help="只检查，不下载")
    ap.add_argument("--target", default="", help="权重根目录，默认 D:/coral-open-weights")
    ap.add_argument("--only", choices=list(SPECS) + ["all"], default="all")
    ap.add_argument("--mirror", default="https://hf-mirror.com")
    a = ap.parse_args()

    root = Path(a.target) if a.target else Path(os.environ.get(
        "CORAL_OPEN_WEIGHTS_DIR", "D:/coral-open-weights"))
    print("=" * 70)
    print("  蓝珊 · 开源模型权重准备")
    print("=" * 70)
    print(f"  权重目录：{root}")
    print(f"  镜像站点：{a.mirror}\n")

    keys = list(SPECS) if a.only == "all" else [a.only]
    missing_any = False
    for k in keys:
        ok, info = check_one(k, root)
        print(f"  {'✅' if ok else '❌'} {k:<12} {SPECS[k]['desc']:<44} {info}")
        if not ok:
            missing_any = True
    if a.check:
        return 0 if not missing_any else 1
    if not missing_any:
        print("\n全部就绪，无需下载。")
        return 0
    print()
    for k in keys:
        ok, _ = check_one(k, root)
        if ok:
            continue
        print(f"--- 下载 {k} ---")
        if fetch(k, root, a.mirror) != 0:
            print("下载失败，可手动从镜像站对应仓库的 Files 页下载后放入上面的目录。")
            return 1
    print("\n完成。运行 tools/selfcheck.py 或 python -c 'import scripts.open_models' 复核。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
