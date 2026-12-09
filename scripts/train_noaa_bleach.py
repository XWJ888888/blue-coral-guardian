#!/usr/bin/env python
"""
NOAA 白化二分类微调（GPU 优先）
============================================================
用 NOAA PIFSC ESD 官方白化数据集（10,419 张 224x224 patch，二分类
CORAL=健康 / CORAL_BL=白化）微调 ViT 分类器，替代/增强现有零训练
的白化副模型，作为「白化主判据」。

为什么用这个数据集：
  · 官方标注、公开可复现（DOI 10.25921/6jgr-pt28 系列）
  · 与现有 NOAA ViT 副模型同源，权重可直接续训（迁移学习，收敛快）
  · 二分类口径干净，规避三分类模型把「严重白化」判 dead 造成的口径错位

设计要点：
  · 从已下载的 NOAA ViT 权重初始化（迁移学习），而非随机训练
  · GPU 自动检测 + AMP 混合精度（RTX 5060 用 bf16 加速）
  · 类别不均衡用 weighted sampler / loss 处理
  · 每轮在 val 上评测，保存最佳权重；结束在 test 上出最终指标
  · 训练曲线与指标写 JSON，可复现、可审计
  · 输出权重目录结构兼容 open_models.py 的 load_open_bleach（可选接入）

用法：
    python train_noaa_bleach.py --epochs 3 --batch-size 32
    python train_noaa_bleach.py --epochs 5 --init-from MODELS/noaa-bleach-vit
    python train_noaa_bleach.py --smoke --epochs 1   # 冒烟测试（子集）
"""
from __future__ import annotations

import argparse
import json
import os
import random
import sys
import time
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent          # .../blue-coral-guardian/CODE
REPO = ROOT.parent                                      # .../blue-coral-guardian（仓库根）
sys.path.insert(0, str(ROOT / "scripts"))

DATA_DIR = REPO / "DATA" / "noaa_bleaching"
OUT_DIR = REPO / "MODELS" / "noaa-bleach-trained"
INIT_DIR = REPO / "MODELS" / "noaa-bleach-vit"
CLASSES = ["CORAL", "CORAL_BL"]          # 健康 / 白化
LABEL2ID = {c: i for i, c in enumerate(CLASSES)}


def set_seed(seed: int):
    random.seed(seed)
    os.environ["PYTHONHASHSEED"] = str(seed)
    try:
        import torch
        import numpy as np
        np.random.seed(seed)
        torch.manual_seed(seed)
        if torch.cuda.is_available():
            torch.cuda.manual_seed_all(seed)
    except ImportError:
        pass


def collect_split(split: str, limit: int | None = None):
    """返回 [(path, label_id)]，兼容 .PNG/.png。"""
    items = []
    for cls in CLASSES:
        d = DATA_DIR / split / cls
        if not d.exists():
            print(f"  ⚠️ 缺少 {d}")
            continue
        # Windows 大小写不敏感，两个 glob 会重复匹配 → 去重
        files = sorted(set(list(d.glob("*.PNG")) + list(d.glob("*.png"))))
        if limit is not None:
            files = files[:limit]
        for p in files:
            items.append((p, LABEL2ID[cls]))
    return items


def build_model(init_from: Path | None, device, num_labels: int = 2):
    from transformers import AutoImageProcessor, AutoModelForImageClassification
    proc_dir = init_from if (init_from and (init_from / "preprocessor_config.json").exists()) else str(INIT_DIR)
    model_dir = init_from if (init_from and (init_from / "config.json").exists()) else str(INIT_DIR)
    print(f"  初始化 processor: {proc_dir}")
    print(f"  初始化 model    : {model_dir}")
    processor = AutoImageProcessor.from_pretrained(str(proc_dir))
    # 若官方权重的分类头已是目标 2 类，直接加载完整权重（保留已训练分类头，迁移更稳）；
    # 否则才指定 num_labels 并允许重映射分类头。
    import json as _json
    need_remap = True
    try:
        cfg = _json.loads((Path(model_dir) / "config.json").read_text(encoding="utf-8"))
        id2label = cfg.get("id2label") or {}
        labels = set(str(v).upper() for v in id2label.values())
        need_remap = not (len(id2label) == num_labels and
                          labels.issuperset({"CORAL", "CORAL_BL"}))
    except Exception:
        pass
    if need_remap:
        print(f"  分类头需重映射（config 类别与 {CLASSES} 不一致）")
        model = AutoModelForImageClassification.from_pretrained(
            str(model_dir), num_labels=num_labels, ignore_mismatched_sizes=True)
    else:
        print("  分类头已是 2 类(CORAL/CORAL_BL)，加载完整官方权重")
        model = AutoModelForImageClassification.from_pretrained(str(model_dir))
    model.to(device)
    return processor, model


def make_loader(items, processor, batch_size: int, shuffle: bool, workers: int, device):
    import torch
    from torch.utils.data import Dataset, DataLoader

    class CoralDS(Dataset):
        def __init__(self, data):
            self.data = data
        def __len__(self):
            return len(self.data)
        def __getitem__(self, i):
            from PIL import Image
            p, y = self.data[i]
            img = Image.open(p).convert("RGB")
            enc = processor(images=img, return_tensors="pt")
            return enc["pixel_values"][0], y

    ds = CoralDS(items)
    # Windows 下 workers>0 需 spawn，默认给 0 更稳；GPU 机器可酌情调大
    return DataLoader(ds, batch_size=batch_size, shuffle=shuffle,
                      num_workers=workers, pin_memory=(device.type == "cuda"))


def evaluate(model, loader, device, use_amp=False):
    import torch
    model.eval()
    correct = total = 0
    tp = fp = fn = tn = 0
    from collections import Counter
    conf = Counter()
    with torch.no_grad():
        for xb, yb in loader:
            xb, yb = xb.to(device), yb.to(device)
            with torch.autocast(device_type=device.type, enabled=use_amp):
                out = model(pixel_values=xb)
            pred = out.logits.argmax(-1)
            correct += (pred == yb).sum().item()
            total += yb.size(0)
            for t, p in zip(yb.tolist(), pred.tolist()):
                conf[(t, p)] += 1
                if t == 1 and p == 1: tp += 1
                elif t == 0 and p == 1: fp += 1
                elif t == 1 and p == 0: fn += 1
                else: tn += 1
    acc = correct / total if total else 0.0
    prec = tp / (tp + fp) if (tp + fp) else 0.0
    rec = tp / (tp + fn) if (tp + fn) else 0.0
    f1 = 2 * prec * rec / (prec + rec) if (prec + rec) else 0.0
    return {
        "acc": round(acc, 4), "precision": round(prec, 4),
        "recall": round(rec, 4), "f1": round(f1, 4),
        "n": total, "tp": tp, "fp": fp, "fn": fn, "tn": tn,
        "confusion": {f"t{t}_p{p}": c for (t, p), c in sorted(conf.items())},
    }


def main():
    ap = argparse.ArgumentParser(description="NOAA 白化二分类微调 (GPU 优先)")
    ap.add_argument("--epochs", type=int, default=3)
    ap.add_argument("--batch-size", type=int, default=32)
    ap.add_argument("--lr", type=float, default=2e-5)
    ap.add_argument("--workers", type=int, default=0)
    ap.add_argument("--init-from", type=str, default=str(INIT_DIR),
                    help="初始化权重目录（默认用已下载的 NOAA ViT）")
    ap.add_argument("--out", type=str, default=str(OUT_DIR))
    ap.add_argument("--smoke", action="store_true", help="冒烟测试：每类只取 32 张")
    ap.add_argument("--seed", type=int, default=42)
    args = ap.parse_args()

    os.environ.setdefault("HF_ENDPOINT", "https://hf-mirror.com")
    set_seed(args.seed)

    import torch
    import torch.nn.functional as F
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    use_amp = device.type == "cuda"
    print(f"[设备] {device}" + (f" — {torch.cuda.get_device_name(0)}" if use_amp else "（CPU，训练会较慢）"))
    print(f"[AMP ] {'bf16/fp16 混合精度' if use_amp else '关闭'}")

    t0 = time.time()
    limit = 32 if args.smoke else None
    train_items = collect_split("train", limit)
    val_items = collect_split("val", limit)
    test_items = collect_split("test", limit)
    # 验证集缺失兜底：从训练集按比例切分，保证 best 权重选择有效、指标可信
    if not val_items and train_items:
        rng = random.Random(args.seed)
        rng.shuffle(train_items)
        n_val = max(1, int(len(train_items) * 0.15))
        val_items = train_items[:n_val]
        train_items = train_items[n_val:]
        print(f"[数据] val 缺失 → 从 train 切分 {len(val_items)} 张作验证（seed={args.seed}）")
    print(f"[数据] train={len(train_items)} val={len(val_items)} test={len(test_items)}")
    if not train_items:
        print("❌ 没有训练数据，请先运行数据下载（tools/download_noaa_dataset.py）")
        sys.exit(1)

    init = Path(args.init_from) if args.init_from else None
    processor, model = build_model(init, device)

    train_loader = make_loader(train_items, processor, args.batch_size, True, args.workers, device)
    val_loader = make_loader(val_items, processor, args.batch_size, False, args.workers, device)
    test_loader = make_loader(test_items, processor, args.batch_size, False, args.workers, device)

    # 类别权重（缓解 CORAL_BL 偏少）
    cnt = Counter(y for _, y in train_items)
    n = len(train_items)
    w_coral = n / (2 * max(cnt.get(0, 1), 1))
    w_bl = n / (2 * max(cnt.get(1, 1), 1))
    print(f"[类别] CORAL={cnt.get(0,0)} CORAL_BL={cnt.get(1,0)}  权重=({w_coral:.2f},{w_bl:.2f})")

    from torch.optim import AdamW
    from torch.optim.lr_scheduler import CosineAnnealingLR
    params = [p for p in model.parameters() if p.requires_grad]
    opt = AdamW(params, lr=args.lr, weight_decay=0.01)
    sched = CosineAnnealingLR(opt, T_max=max(args.epochs, 1))
    # torch 2.11: 新版 API torch.amp.GradScaler(device, enabled)；旧版 torch.cuda.amp 兜底
    try:
        scaler = torch.amp.GradScaler("cuda", enabled=use_amp)
    except (AttributeError, TypeError):
        scaler = torch.cuda.amp.GradScaler(enabled=use_amp)

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    history = []
    best_val_f1 = -1.0

    for ep in range(1, args.epochs + 1):
        model.train()
        ep_loss = 0.0
        nb = 0
        for xb, yb in train_loader:
            xb, yb = xb.to(device), yb.to(device)
            opt.zero_grad(set_to_none=True)
            with torch.autocast(device_type=device.type, enabled=use_amp):
                out_logits = model(pixel_values=xb).logits
                weights = torch.tensor([w_coral, w_bl], device=device)
                loss = F.cross_entropy(out_logits, yb, weight=weights)
            scaler.scale(loss).backward()
            scaler.step(opt)
            scaler.update()
            ep_loss += loss.item()
            nb += 1
        sched.step()
        val = evaluate(model, val_loader, device, use_amp)
        avg_loss = ep_loss / max(nb, 1)
        print(f"[Epoch {ep}/{args.epochs}] loss={avg_loss:.4f} val_acc={val['acc']:.3f} "
              f"val_f1={val['f1']:.3f} val_recall(白化)={val['recall']:.3f}")
        history.append({"epoch": ep, "loss": round(avg_loss, 4), **val})
        if val["f1"] > best_val_f1:
            best_val_f1 = val["f1"]
            model.save_pretrained(str(out))
            processor.save_pretrained(str(out))
            print(f"  ✅ 保存最佳权重 (val_f1={best_val_f1:.3f})")

    # 关键：评测必须用「已保存的最佳权重」重新加载，避免报告的是最后一轮、交付的是第一轮
    if best_val_f1 >= 0 and (out / "config.json").exists():
        from transformers import AutoModelForImageClassification as _AM
        print(f"\n[重载] 载入最佳权重(val_f1={best_val_f1:.3f})再做测试集评测，确保报告与交付一致")
        model = _AM.from_pretrained(str(out)).to(device)
    test = evaluate(model, test_loader, device, use_amp)
    print("\n========== 测试集最终指标 ==========")
    print(f"  准确率 accuracy : {test['acc']:.1%}")
    print(f"  精确率 precision: {test['precision']:.1%}  （判白化中有多少真白化）")
    print(f"  召回率 recall   : {test['recall']:.1%}  （真白化中有多少被抓到）")
    print(f"  F1             : {test['f1']:.1%}")
    print(f"  混淆矩阵        : {test['confusion']}")
    print(f"  总耗时          : {time.time()-t0:.1f}s")
    print("====================================")

    report = {
        "dataset": str(DATA_DIR),
        "classes": CLASSES,
        "init_from": str(init) if init else None,
        "epochs": args.epochs, "batch_size": args.batch_size, "lr": args.lr,
        "device": str(device),
        "gpu": torch.cuda.get_device_name(0) if use_amp else None,
        "smoke": args.smoke,
        "counts": {"train": len(train_items), "val": len(val_items), "test": len(test_items)},
        "val_source": "official_val" if (DATA_DIR / "val" / "CORAL").exists()
                      and any((DATA_DIR / "val" / "CORAL").glob("*.PNG")) else "split_from_train",
        "best_val_f1": round(best_val_f1, 4),
        "note": "测试集指标由已保存的最佳权重重载后测得，与交付权重一致",
        "history": history,
        "test": test,
        "elapsed_s": round(time.time() - t0, 1),
    }
    (out / "train_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"报告写入 {out / 'train_report.json'}")


if __name__ == "__main__":
    main()
