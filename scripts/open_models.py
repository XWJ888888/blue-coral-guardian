"""
开源模型适配层（Open Weights Backend）
============================================================
原交付包的 weights/ 被 gitignore 且 Release 已 404，导致 AI 识别/白化不可用。
本模块用**可公开下载的等价/更优模型**补齐，且严格适配 serve_fusion.py 的既有契约：
  · SEG     -> OpenSegmenter，接口与 CoralSegmenter 完全一致
  · SPECIES -> {"model", "classes", "size", "tf"}（model 接收 (B,3,H,W) 返回 logits）
  · BLEACH  -> {"model", "classes", "size", "temp", "name", "tf"}

模型架构（与最新方案一致；均可通过 hf-mirror.com 在国内下载）：
  · 第 1 模型 / 覆盖率：segformer-coralscapes（SegFormer-B2，Coralscapes）
            —— 39 底栖类语义分割，与原项目同模型同数据集（mIoU 0.548）
  · 第 2 模型 / 白化主判据：优先级顺序
            (a) 若存在微调权重 noaa-bleach-trained（NOAA ViT 二分类，迁移学习）
                —— 用新数据集重训，作为白化主判据
            (b) 否则 shahukareem/coral-classification（Beit 三分类）
  · 第 2 模型 / 白化交叉验证：NOAA ViT 二分类（官方权重，或 Beit 互为交叉验证）
            —— 双模型共识 / 弃权，规避三分类把严重白化判 dead 的口径错位
  · 第 3 模型 / 属级：imageomics/bioclip-2（BioCLIP 2，ViT-L/14）
            —— 生物专用 CLIP，零样本识别珊瑚属（属级结果仅供参考）

白化二分类官方口径：CORAL=健康 / CORAL_BL=白化；经规范化统一映射为
(healthy, bleached, dead) 三态契约。trained 权重加载后即成为主判据。

依赖只在真正加载模型时才 import；本模块本身可被静态检查而不装 torch。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
# 权重目录：环境变量 > 脚本同级 ../models（服务器布局）> D 盘（本地 Windows 布局）
# 语义化子目录由 tools/download_open_weights.py 预下载，见 docs/开源模型接入与迭代优化.md
_SIBLING_MODELS = ROOT.parent / "models"
_WIN_MODELS = Path("D:/blue-coral-guardian/MODELS")
DEFAULT_WEIGHTS_DIR = _SIBLING_MODELS if _SIBLING_MODELS.exists() else _WIN_MODELS
OPEN_ROOT = Path(os.environ.get("CORAL_OPEN_WEIGHTS_DIR", str(DEFAULT_WEIGHTS_DIR)))

# ---- 模型仓库（hf-mirror 可访问）----
REPO_SEG = "EPFL-ECEO/segformer-b2-finetuned-coralscapes-1024-1024"
REPO_BLEACH_MAIN = "shahukareem/coral-classification"                       # Beit 三分类
REPO_BLEACH_ALT = "NMFS-OSI/noaa-esd-coral-bleaching-vit-classifier-v1"     # NOAA 二分类
REPO_SPECIES = "imageomics/bioclip-2"                                        # BioCLIP 2（ViT-L/14）

# ---- 语义化目录名（下载脚本落盘位置），优先于 repo 名查找 ----
# 这样无论用 hf_hub_download（repo 名目录）还是预下载脚本（语义名目录）都能命中
DIR_ALIAS = {
    "seg": "segformer-coralscapes",
    "bleach_main": "bleach-beit-3class",
    "bleach_alt": "noaa-bleach-vit",
    "species": "bioclip-2",
}

# ---- 白化标签归一化：原服务依赖 classes 集合一致才能做共识 ----
CANON_BLEACH = ("healthy", "bleached", "dead")
BLEACH_ALIASES = {
    # 规范小写
    "healthy": "healthy", "bleached": "bleached", "dead": "dead",
    # Beit 三分类（首字母大写）
    "Healthy": "healthy", "Bleached": "bleached", "Dead": "dead",
    # NOAA 二分类
    "CORAL": "healthy", "coral": "healthy",
    "CORAL_BL": "bleached", "coral_bl": "bleached",
    "DEAD": "dead",
}
# BioCLIP 零样本用的 34 属提示词（与原项目 34 属体系一致）
GENUS_PROMPTS = [
    "Acropora", "Porites", "Montipora", "Pocillopora", "Stylophora",
    "Favia", "Favites", "Platygyra", "Lobophyllia", "Symphyllia",
    "Echinopora", "Hydnophora", "Galaxea", "Turbinaria", "Millepora",
    "Orbicella", "Montastraea", "Agaricia", "Diploria", "Fungia",
    "Herpolitha", "Euphyllia", "Plerogyra", "Alcyonacea", "Gorgonia",
    "Sarcophyton", "Sinularia", "Capnella", "Clavularia", "Zoantharia",
    "Corallimorpharia", "Mussa", "Leptastrea", "Cyphastrea",
]


def _repo_dir(repo: str, alias: str | None = None) -> Path:
    """语义目录优先，兼容 repo 名目录（hf_hub_download 默认落点）。"""
    if alias and (OPEN_ROOT / DIR_ALIAS.get(alias, alias)).exists():
        return OPEN_ROOT / DIR_ALIAS[alias]
    return OPEN_ROOT / repo.replace("/", "__")


def _ensure_repo(repo: str, files: list[str], alias: str | None = None) -> Path:
    """按需下载模型文件到 OPEN_ROOT（走 hf-mirror，国内可用）。"""
    dest = _repo_dir(repo, alias)
    needed = [f for f in files if not (dest / f).exists()]
    if not needed:
        return dest
    os.environ.setdefault("HF_ENDPOINT", "https://hf-mirror.com")
    try:
        from huggingface_hub import hf_hub_download
    except ImportError as e:
        raise RuntimeError("需要 huggingface_hub：pip install -r requirements-open.txt") from e
    dest.mkdir(parents=True, exist_ok=True)
    for filename in needed:
        hf_hub_download(repo_id=repo, filename=filename, local_dir=str(dest))
    return dest


# ============================================================ 覆盖率分割
class OpenSegmenter:
    """与 CoralSegmenter 接口一致的 Coralscapes SegFormer-B2 适配器。"""

    def __init__(self, model_dir: Path | None = None, device=None, size: int = 1024):
        import numpy as np  # noqa: F401  保持导入检查可发现
        import torch
        from transformers import SegformerForSemanticSegmentation, SegformerImageProcessor
        from segment_coral import functional_group

        self.size = size
        self.device = device or ("cuda" if torch.cuda.is_available() else "cpu")
        d = Path(model_dir) if model_dir else _repo_dir(REPO_SEG, "seg")
        self.processor = SegformerImageProcessor.from_pretrained(str(d))
        self.model = SegformerForSemanticSegmentation.from_pretrained(str(d)).to(self.device).eval()

        # EPFL 权重 config 的 id2label 是纯数字；标签名来自 Coralscapes 数据集
        # （下载脚本会写 id2label.json 到这里；这里做兜底）
        id2label_path = d / "id2label.json"
        if id2label_path.exists():
            import json
            self.id2label = {int(k): v for k, v in json.loads(id2label_path.read_text("utf-8")).items()}
        else:
            from coralscapes_labels import ID2LABEL  # 随附的 39 类映射
            self.id2label = dict(ID2LABEL)
        self.n_classes = max(self.id2label) + 1
        self.label2color = {}
        self._functional_group = functional_group
        self._torch = torch

    def segment(self, img):
        """返回 (pred_mask[H,W], cls_frac, grp) —— 与 CoralSegmenter 完全同构。"""
        import numpy as np
        import torch
        import torch.nn.functional as F
        from PIL import Image

        img = img.convert("RGB")
        W0, H0 = img.size
        scale = self.size / max(W0, H0)
        nw = max(32, int(W0 * scale) // 32 * 32)
        nh = max(32, int(H0 * scale) // 32 * 32)
        small = img.resize((nw, nh), Image.BILINEAR)
        with torch.no_grad():
            inputs = self.processor(images=small, return_tensors="pt").to(self.device)
            logits = self.model(**inputs).logits
            up = F.interpolate(logits, size=(nh, nw), mode="bilinear", align_corners=False)
            pred = up.argmax(1)[0].cpu().numpy().astype(np.uint8)

        total = pred.size
        cls_frac: dict[str, float] = {}
        for cid, cnt in zip(*np.unique(pred, return_counts=True)):
            cls_frac[self.id2label.get(int(cid), f"class_{cid}")] = float(cnt) / total
        grp: dict[str, float] = {}
        for name, frac in cls_frac.items():
            g = self._functional_group(name)
            grp[g] = grp.get(g, 0.0) + frac
        return pred, cls_frac, grp


def load_open_segmenter(size: int = 1024) -> OpenSegmenter:
    _ensure_repo(REPO_SEG, ["config.json", "preprocessor_config.json", "model.safetensors"], "seg")
    return OpenSegmenter(_repo_dir(REPO_SEG, "seg"), size=size)


# ============================================================ 白化分类
class _CanonicalBleachModel:
    """把任意白化分类头重排成 (healthy, bleached, dead) 固定顺序 + TTA。

    原服务直接对 model(x) 的输出做 softmax，所以这里必须返回 logits。
    缺失类别（NOAA 二分类没有 dead）用 -30 logit 兜底，softmax 后≈0。
    """

    def __init__(self, base, src_id2label: dict[int, str], tta: bool = True):
        import torch
        self.base = base
        self.tta = tta
        src_to_canon: dict[int, int] = {}
        for idx, label in src_id2label.items():
            canon = BLEACH_ALIASES.get(str(label).strip(), None)
            if canon is None:
                low = str(label).lower()
                canon = next((c for c in CANON_BLEACH if c in low), None)
            if canon is not None:
                src_to_canon[int(idx)] = CANON_BLEACH.index(canon)
        if not src_to_canon:
            raise ValueError(f"无法识别白化类别标签：{src_id2label}")
        self.mapping = src_to_canon
        self._torch = torch

    def __call__(self, x):
        torch = self._torch
        import torch.nn.functional as F

        def _one(t):
            logits = self.base(pixel_values=t).logits
            out = torch.full((logits.shape[0], len(CANON_BLEACH)), -30.0,
                             dtype=logits.dtype, device=logits.device)
            for src, canon in self.mapping.items():
                if src < logits.shape[1]:
                    out[:, canon] = logits[:, src]
            return out

        if not self.tta:
            return _one(x)
        # TTA：水平翻转 + 轻微多尺度，降低水下光照/角度带来的波动
        outs = [_one(x), _one(torch.flip(x, dims=[3]))]
        B, C, H, W = x.shape
        for scale in (0.92, 1.08):
            xs = F.interpolate(x, size=(max(16, int(H * scale)), max(16, int(W * scale))),
                               mode="bilinear", align_corners=False)
            xs = F.interpolate(xs, size=(H, W), mode="bilinear", align_corners=False)
            outs.append(_one(xs))
        return torch.stack(outs).mean(0)


def _image_transform(size: int):
    import torchvision.transforms as T
    return T.Compose([
        T.Resize(int(size * 1.14)), T.CenterCrop(size), T.ToTensor(),
        T.Normalize([0.485, 0.456, 0.406], [0.229, 0.224, 0.225]),
    ])


def load_open_bleach(tta: bool | None = None) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """加载白化主模型 + 共识副模型。返回两个与 serve_fusion 同构的字典。

    主判据优先级（环境变量 CORAL_BLEACH_TRAINED_DIR）：
      · 若存在微调后的 NOAA 二分类权重（train_noaa_bleach.py 产出），用它作主判据，
        Beit 三分类降级为交叉验证副模型 —— 二分类口径干净，规避 dead/bleached 错位。
      · 否则维持原设计：Beit 三分类主 + NOAA 二分类副。
    """
    from transformers import AutoModelForImageClassification, AutoImageProcessor

    if tta is None:
        tta = os.environ.get("CORAL_OPEN_TTA", "1").strip() not in ("0", "false", "no")
    primary = alt = None

    trained_dir = os.environ.get("CORAL_BLEACH_TRAINED_DIR", "").strip()
    if trained_dir and (Path(trained_dir) / "config.json").exists():
        # 微调权重作主判据；原有 Beit 三分类降级为交叉验证副模型
        mt = AutoModelForImageClassification.from_pretrained(trained_dir).eval().to(
            "cuda" if __import__("torch").cuda.is_available() else "cpu")
        id2t = {int(k): v for k, v in mt.config.id2label.items()}
        primary = {
            "model": _CanonicalBleachModel(mt, id2t, tta=tta),
            "classes": list(CANON_BLEACH),
            "size": 224,
            "temp": float(os.environ.get("CORAL_OPEN_BLEACH_TEMP", "1.0")),
            "name": "trained:noaa-bleach-2class",
            "tf": _image_transform(224),
        }
        # 副模型用原 Beit 三分类（交叉验证）
        d_beit = _ensure_repo(REPO_BLEACH_MAIN,
                              ["config.json", "preprocessor_config.json", "pytorch_model.bin"], "bleach_main")
        mb = AutoModelForImageClassification.from_pretrained(str(d_beit)).eval().to(
            "cuda" if __import__("torch").cuda.is_available() else "cpu")
        id2b = {int(k): v for k, v in mb.config.id2label.items()}
        alt = {
            "model": _CanonicalBleachModel(mb, id2b, tta=tta),
            "classes": list(CANON_BLEACH),
            "size": 224, "temp": 1.0,
            "name": "open:beit-bleach-3class",
            "tf": _image_transform(224),
        }
        print(f"[白化] 主判据=微调版NOAA二分类({trained_dir})，交叉验证=Beit三分类")
        return primary, alt

    d = _ensure_repo(REPO_BLEACH_MAIN, ["config.json", "preprocessor_config.json", "pytorch_model.bin"], "bleach_main")
    model = AutoModelForImageClassification.from_pretrained(str(d)).eval().to(
        "cuda" if __import__("torch").cuda.is_available() else "cpu")
    id2label = {int(k): v for k, v in model.config.id2label.items()}
    primary = {
        "model": _CanonicalBleachModel(model, id2label, tta=tta),
        "classes": list(CANON_BLEACH),
        "size": 224,
        "temp": float(os.environ.get("CORAL_OPEN_BLEACH_TEMP", "1.0")),
        "name": "open:beit-bleach-3class",
        "tf": _image_transform(224),
    }

    d2 = _ensure_repo(REPO_BLEACH_ALT, ["config.json", "preprocessor_config.json", "model.safetensors"], "bleach_alt")
    model2 = AutoModelForImageClassification.from_pretrained(str(d2)).eval().to(
        "cuda" if __import__("torch").cuda.is_available() else "cpu")
    id2label2 = {int(k): v for k, v in model2.config.id2label.items()}
    alt = {
        "model": _CanonicalBleachModel(model2, id2label2, tta=tta),
        "classes": list(CANON_BLEACH),
        "size": 224,
        "temp": 1.0,
        "name": "open:noaa-vit-bleach-2class",
        "tf": _image_transform(224),
    }
    return primary, alt


# ============================================================ 属级识别（BioCLIP 零样本）
class _BioClipGenusModel:
    """把 CLIP 图像塔输出成 (B, 34) logits，直接套用原服务的 softmax+topk 逻辑。"""

    def __init__(self, model, tokenizer, text_features, logit_scale):
        import torch
        self.model = model
        self.tokenizer = tokenizer
        self.text_features = text_features
        self.logit_scale = logit_scale
        self._torch = torch

    def __call__(self, x):
        with self._torch.no_grad():
            feat = self.model.encode_image(x)
            feat = feat / feat.norm(dim=-1, keepdim=True)
            return self.logit_scale.exp() * feat @ self.text_features.T


class _OpenClipTransform:
    def __init__(self, preprocess, dtype=None):
        self.preprocess = preprocess
        self.dtype = dtype

    def __call__(self, img):
        x = self.preprocess(img)
        return x.to(self.dtype) if self.dtype is not None else x


def load_open_species() -> dict[str, Any] | None:
    if os.environ.get("CORAL_OPEN_SPECIES", "1").strip() in ("0", "false", "no"):
        return None
    try:
        import torch
        import open_clip
    except ImportError as e:
        print(f"[跳过] 属级模型需要 open_clip_torch：{e}")
        return None
    d = _ensure_repo(REPO_SPECIES, [
        "open_clip_config.json", "open_clip_model.safetensors",
        "tokenizer.json", "special_tokens_map.json", "merges.txt", "vocab.json",
    ], "species")
    # BioCLIP 2 官方架构是 ViT-L/14（embed_dim 768, width 1024, 24 层）；
    # 旧代码写死 ViT-H-14（那是 BioCLIP 2.5），权重与架构不匹配会直接加载失败。
    model_name = "ViT-L-14"
    weight = d / "open_clip_model.safetensors"
    if not weight.exists():
        weight = d / "open_clip_pytorch_model.bin"
    model, _, preprocess = open_clip.create_model_and_transforms(
        model_name, pretrained=str(weight))
    device = "cuda" if torch.cuda.is_available() else "cpu"
    # 云端 2核4G 无 GPU：fp16 加载可把 BioCLIP 显存/内存从 ~2GB 降到 ~1GB，
    # 避免与 SegFormer、白化 ViT 同时加载时把机器挤爆。只在 CPU 且显式开启时启用。
    half = (device == "cpu" and os.environ.get("CORAL_CLIP_HALF", "1").strip() not in ("0", "false", "no"))
    kwargs = {"pretrained": str(weight)}
    if half:
        kwargs["precision"] = "fp16"   # 直接半精度载入，避免 fp32→fp16 双份内存峰值
    model, _, preprocess = open_clip.create_model_and_transforms(model_name, **kwargs)
    model = model.to(device).eval()
    dtype = next(model.parameters()).dtype
    tokenizer = open_clip.get_tokenizer(model_name)
    prompts = [f"a photo of {g} coral" for g in GENUS_PROMPTS]
    with torch.no_grad():
        tokens = tokenizer(prompts).to(device)
        text_feat = model.encode_text(tokens)
        text_feat = text_feat / text_feat.norm(dim=-1, keepdim=True)
    return {
        "model": _BioClipGenusModel(model, tokenizer, text_feat, model.logit_scale),
        "classes": list(GENUS_PROMPTS),
        "size": 224,
        "tf": _OpenClipTransform(preprocess, dtype=dtype),
    }


def backend_status() -> dict[str, Any]:
    """供 /health 使用的后端状态快照（不做任何下载）。"""
    return {
        "backend": "open-weights",
        "weightsDir": str(OPEN_ROOT),
        "segmenter": _repo_dir(REPO_SEG, "seg").exists(),
        "bleachPrimary": _repo_dir(REPO_BLEACH_MAIN, "bleach_main").exists(),
        "bleachAlt": _repo_dir(REPO_BLEACH_ALT, "bleach_alt").exists(),
        "species": _repo_dir(REPO_SPECIES, "species").exists(),
        "speciesArch": "ViT-L-14 (BioCLIP 2)",
        "bleachTrained": bool(os.environ.get("CORAL_BLEACH_TRAINED_DIR", "").strip())
                         and (Path(os.environ.get("CORAL_BLEACH_TRAINED_DIR", "")) / "config.json").exists(),
        "tta": os.environ.get("CORAL_OPEN_TTA", "1").strip() not in ("0", "false", "no"),
    }
