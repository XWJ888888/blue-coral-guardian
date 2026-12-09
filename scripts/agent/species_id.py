#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
agent.species_id —— ⑤ 属 → 种的识别增强（种级结论）
======================================================
原有 APP 用 BioCLIP 零样本做**属级**（34 属）。用户要求"必须到种"。本模块在
不替换任何既有权重的前提下，把属级结论细化到种：

    分割掩膜取珊瑚主体 → BioCLIP 图像嵌入
        ├─ 属打分：34 个属提示词（与原有口径一致，仅作先验）
        ├─ 种打分：图鉴 217 个双名法物种的提示词嵌入（多模板平均）
        ├─ 区域先验：GBIF 在「南海 + 珊瑚金三角」的出现记录（build_species_prior.py）
        └─ 融合：P(种) ∝ softmax(CLIP 相似度) × P(属)^α × 区域先验^β

三条增强（相比纯零样本）：
  1. **属约束**：只在胜出的 2~3 个属里选种，避免 217 类扁平分类的互相干扰；
  2. **区域先验**：图鉴里有、但本海域无记录的种降权（南海/珊瑚金三角优先）；
  3. **少量样本探针**（可选）：用 iNaturalist 研究级标注图训练一个线性头
     （`train_probe`，岭回归闭式解，纯 numpy），有探针时作为主判据，
     并把零样本结果作为对照。真实识别率由 `eval_species_id.py` 产出。

输出（严格标注可信度，低置信只给属级 + 复核）：
    {"top1": {...}, "top5": [...], "reliable": bool, "level": "species|genus",
     "basis": [...], "citations": [...], "note": "..."}
"""
from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path

from . import config

ROOT = Path(__file__).resolve().parent.parent.parent
CATALOG = ROOT / "data" / "corals" / "coral_species.json"
PRIOR = ROOT / "data" / "agent" / "species_prior.json"
PROBE = Path(config.AGENT_DIR / "species_probe.npz")
FEAT_CACHE = Path(config.AGENT_DIR / "species_textfeat.npz")
# v17 端到端微调骨干（952 类，46,852 张语料，8 视角 TTA test top1≈0.686）——种级主判据
VISUAL_DIR = ROOT.parent / "logs" / "models" / "visual"
VISUAL_NPZ = VISUAL_DIR / "species_visual_probe_v17.npz"
VISUAL_PTH = VISUAL_DIR / "mobilenet_v3_small_coral_v17.pth"

TEMPLATES = (
    "a close-up underwater photo of the coral species {sp}",
    "an underwater photograph of a {sp} coral colony on a reef",
    "{sp} stony coral, underwater reef scene",
)

GENUS_CN = {}


def load_species(catalog_path: Path | None = None) -> list[dict]:
    p = Path(catalog_path or CATALOG)
    items = json.loads(p.read_text(encoding="utf-8"))["items"]
    out, seen = [], set()
    import re
    for it in items:
        latin = (it.get("latin") or "").strip()
        if not re.match(r"^[A-Z][a-z]+ [a-z-]+$", latin) or latin in seen:
            continue
        seen.add(latin)
        gcn = it.get("genusCn") or ""
        if it.get("genus") and gcn:
            GENUS_CN.setdefault(it["genus"], gcn)
        out.append({
            "scientificName": latin, "nameCn": it.get("name") or "", "genus": it.get("genus") or latin.split()[0],
            "family": it.get("family") or "", "form": it.get("formCn") or "",
            "bleachingRisk": it.get("bleachingRisk") or "", "group": it.get("group") or "",
            "depth": it.get("depthM") or "", "protection": it.get("protection") or "",
            "id": it.get("id"),
        })
    return out


def load_prior(path: Path | None = None) -> dict:
    p = Path(path or PRIOR)
    if not p.exists():
        return {}
    try:
        return json.loads(p.read_text(encoding="utf-8")).get("species", {})
    except Exception:
        return {}


def _bank_size(probe: dict | None) -> int:
    """kNN 库里的标注图数量（bank 是 ndarray，不能直接 bool 判断）。"""
    try:
        b = (probe or {}).get("bank")
        return 0 if b is None else int(len(b))
    except Exception:
        return 0


def _softmax(xs: list[float], t: float = 1.0) -> list[float]:
    m = max(xs) if xs else 0.0
    ex = [math.exp((x - m) / max(t, 1e-6)) for x in xs]
    s = sum(ex) or 1.0
    return [e / s for e in ex]


class SpeciesIdentifier:
    """种级识别器（懒加载；模型不可用时优雅降级为属级）。"""

    def __init__(self, species: list[dict] | None = None, prior: dict | None = None):
        self.species = species or load_species()
        self.prior = load_prior() if prior is None else prior
        # 学名去重：图鉴里同一物种可能同时有异名与本名（如 Acropora formosa /
        # A. muricata 在 GBIF 会归并到同一接受名）。若异名的接受名也在图鉴里，
        # 直接丢掉该异名条目，避免同一物种占两个候选、把置信度摊薄。
        if self.prior:
            names = {s["scientificName"] for s in self.species}
            kept = []
            for s in self.species:
                rec = self.prior.get(s["scientificName"]) or {}
                w = rec.get("worms") or {}
                status = w.get("status")
                valid = w.get("validName")
                if status and status != "accepted" and valid and valid in names and valid != s["scientificName"]:
                    continue
                if status and status != "accepted" and valid:
                    s = dict(s, acceptedName=valid, nameStatus=status)
                kept.append(s)
            self.species = kept
        self._by_genus: dict[str, list[int]] = {}
        for i, s in enumerate(self.species):
            self._by_genus.setdefault(s["genus"], []).append(i)
        self._model = None       # open_clip model
        self._tf = None
        self._text_feat = None   # (N, D)
        self._genus_classes: list[str] = []
        self._genus_feat = None
        self._probe = None
        self._v14 = None         # v14 端到端微调骨干（懒加载）
        self._v14_err = None
        self._load_error = None

    # ---------------- 模型 ----------------
    def _ensure_model(self) -> bool:
        if self._model is not None:
            return True
        if self._load_error:
            return False
        try:
            import torch
            from open_models import load_open_species
            d = load_open_species()
            if not d:
                self._load_error = "BioCLIP 未加载"
                return False
            inner = d["model"]
            self._model = inner.model
            self._tokenizer = inner.tokenizer
            self._tf = d["tf"]
            self._genus_classes = list(d["classes"])
            self._genus_feat = inner.text_features
            self._torch = torch
            self._device = next(self._model.parameters()).device
            self._build_species_feat()
            return True
        except Exception as e:
            self._load_error = f"{type(e).__name__}: {e}"
            return False

    def _build_species_feat(self) -> None:
        import numpy as np
        key = hashlib.md5(("|".join(s["scientificName"] for s in self.species)).encode()).hexdigest()
        cache_key = f"feat_{key}"
        try:
            z = np.load(FEAT_CACHE, allow_pickle=True)
            if cache_key in z:
                self._text_feat = z[cache_key]
                return
        except Exception:
            pass
        torch = self._torch
        prompts, owner = [], []
        for i, s in enumerate(self.species):
            for t in TEMPLATES:
                prompts.append(t.format(sp=s["scientificName"]))
                owner.append(i)
        feats = []
        with torch.no_grad():
            for j in range(0, len(prompts), 64):
                tok = self._tokenizer(prompts[j:j + 64]).to(self._device)
                f = self._model.encode_text(tok)
                f = f / f.norm(dim=-1, keepdim=True)
                feats.append(f.cpu().numpy())
        import numpy as np
        F = np.concatenate(feats, 0)
        # 每个物种多模板取均值再归一化
        M = np.zeros((len(self.species), F.shape[1]), dtype="float32")
        cnt = np.zeros(len(self.species), dtype="float32")
        for k, i in enumerate(owner):
            M[i] += F[k]
            cnt[i] += 1
        M /= np.maximum(cnt[:, None], 1)
        M /= np.maximum(np.linalg.norm(M, axis=1, keepdims=True), 1e-6)
        self._text_feat = M
        try:
            np.savez(FEAT_CACHE, **{cache_key: M})
        except Exception:
            pass

    # ---------------- 探针（可选） ----------------
    def _fusion_weights(self) -> dict:
        w = {"probe": 0.5, "knn": 0.3, "zero": 0.2}
        try:
            m = json.loads((config.AGENT_DIR / "metrics.json").read_text(encoding="utf-8"))
            f = (m.get("speciesEval") or {}).get("fusion") or {}
            if f:
                w["probe"] = float(f.get("probe", w["probe"]))
                w["knn"] = float(f.get("knn", w["knn"]))
                w["zero"] = float(f.get("zeroShot", w["zero"]))
        except Exception:
            pass
        return w

    def _knn_probs(self, emb) -> dict:
        """余弦检索最近似样例 → 物种概率分布（细粒度物种上很稳）。"""
        import numpy as np
        p = self._probe or {}
        bank = p.get("bank")
        by = p.get("bank_y")
        labels = list(p.get("labels") or [])
        if bank is None or by is None or not len(labels):
            return {}
        try:
            bank = np.asarray(bank, dtype="float32")
            by = np.asarray(by, dtype="int64")
            q = emb.astype("float32")
            sims = bank @ q
            k = min(12, sims.shape[0])
            idx = np.argpartition(-sims, k - 1)[:k]
            w = np.exp((sims[idx] - sims[idx].max()) / 0.05)
            out: dict[str, float] = {}
            for s_i, wi in zip(idx, w):
                lab = labels[int(by[s_i])]
                out[lab] = out.get(lab, 0.0) + float(wi)
            tot = sum(out.values()) or 1.0
            return {k2: v / tot for k2, v in out.items()}
        except Exception:
            return {}

    def load_probe(self) -> bool:
        if self._probe is not None:
            return True
        if not PROBE.exists():
            return False
        try:
            import numpy as np
            z = np.load(PROBE, allow_pickle=True)
            labels = list(z["labels"])
            W = z["W"]
            # 探针只覆盖训练过的物种；其余回退零样本
            idx = [i for i, s in enumerate(self.species) if s["scientificName"] in set(labels)]
            probe = {"W": W, "labels": labels, "idx": idx}
            # kNN 检索库（若训练时已保存）
            if "bank" in z.files and "bank_y" in z.files:
                probe["bank"] = z["bank"]
                probe["bank_y"] = z["bank_y"]
            self._probe = probe
            return len(idx) > 0
        except Exception:
            return False

    # ---------------- v17 端到端微调骨干（952 类，320px） ----------------
    def _ensure_visual(self) -> bool:
        if self._v14 is not None:
            return True
        if self._v14_err:
            return False
        if not (VISUAL_NPZ.exists() and VISUAL_PTH.exists()):
            self._v14_err = "v14 产物缺失"
            return False
        try:
            import numpy as np
            import torch
            from torchvision import models as _tvm
            from torchvision import transforms as _T
            z = np.load(VISUAL_NPZ, allow_pickle=True)
            labels = [str(x) for x in z["labels"]]
            m = _tvm.mobilenet_v3_small(weights=None, num_classes=len(labels))
            m.load_state_dict(torch.load(VISUAL_PTH, map_location="cpu"), strict=True)
            m.eval()
            self._v14 = {
                "model": m,
                "labels": labels,
                "bank": z["bank"] if "bank" in z.files else None,
                "bank_y": z["bank_y"] if "bank_y" in z.files else None,
                "tf": _T.Compose([
                    # 与 v16/v17 训练、TTA 评测同口径（320px），避免分辨率错配损失精度
                    _T.Resize((332, 332)), _T.CenterCrop(320), _T.ToTensor(),
                    _T.Normalize([0.485, 0.456, 0.406], [0.229, 0.224, 0.225]),
                ]),
            }
            self._torch = torch
            return True
        except Exception as e:
            self._v14_err = f"{type(e).__name__}: {e}"
            return False

    def _visual_views(self, image, multi_view: bool = True):
        from PIL import Image as PILImage
        imgs = [image.convert("RGB")]
        if multi_view:
            base = imgs[0]
            w, h = base.size
            short = min(w, h)
            for ratio in (0.85, 0.70):
                cw, ch = int(short * ratio), int(short * ratio)
                left, top = (w - cw) // 2, (h - ch) // 2
                imgs.append(base.crop((left, top, left + cw, top + ch)))
            # 水平翻转 TTA：与 embed_image 同口径，消除朝向偏差
            imgs = imgs + [im.transpose(PILImage.FLIP_LEFT_RIGHT) for im in imgs]
        return imgs

    def visual_probs(self, image, multi_view: bool = True) -> dict:
        """v14 骨干端到端物种概率：6 视角 TTA 平均 softmax，top-64 返回。"""
        if not self._ensure_visual():
            return {}
        import numpy as np
        torch = self._torch
        v = self._v14
        try:
            imgs = self._visual_views(image, multi_view)
            with torch.no_grad():
                xs = torch.stack([v["tf"](im) for im in imgs])
                m = v["model"]
                feat = torch.flatten(m.avgpool(m.features(xs)), 1)   # (N,576)
                logits = m.classifier(feat)                          # (N,C)
                p = torch.softmax(logits, dim=1).mean(dim=0).numpy()
            order = np.argsort(-p)
            return {v["labels"][int(i)]: float(p[i]) for i in order[:64]}
        except Exception:
            return {}

    def _visual_knn_probs(self, image, multi_view: bool = False) -> dict:
        """v14 特征空间 kNN 检索概率（复用 npz 内训练特征库）。"""
        v = self._v14
        if not self._ensure_visual() or v.get("bank") is None or v.get("bank_y") is None:
            return {}
        import numpy as np
        try:
            torch = self._torch
            imgs = self._visual_views(image, multi_view)
            with torch.no_grad():
                xs = torch.stack([v["tf"](im) for im in imgs])
                m = v["model"]
                feat = torch.flatten(m.avgpool(m.features(xs)), 1)
                q = feat.mean(dim=0).cpu().numpy().astype("float32")
            bank = np.asarray(v["bank"], dtype="float32")
            by = np.asarray(v["bank_y"], dtype="int64")
            sims = bank @ q
            k = min(12, sims.shape[0])
            idx = np.argpartition(-sims, k - 1)[:k]
            w = np.exp((sims[idx] - sims[idx].max()) / 0.05)
            labels = v["labels"]
            out: dict[str, float] = {}
            for s_i, wi in zip(idx, w):
                lab = labels[int(by[s_i])]
                out[lab] = out.get(lab, 0.0) + float(wi)
            tot = sum(out.values()) or 1.0
            return {k2: x / tot for k2, x in out.items()}
        except Exception:
            return {}

    # ---------------- 推理 ----------------
    def embed_image(self, image, multi_view: bool = True) -> "object":
        """BioCLIP 图像嵌入。

        multi_view=True 时启用**多视角 TTA**（测试时增强）：整图 + 中心 85% 裁切
        + 中心 70% 裁切，再各做一次水平翻转，共 6 视角，嵌入向量取平均后归一化。
        细粒度物种识别里，中心裁切抑制边缘底质/藻类干扰，水平翻转消除朝向偏差，
        多视角平均显著降低单视角抖动，属于不重训模型即可稳定提精度的标准做法。
        """
        import numpy as np
        from PIL import Image as PILImage
        torch = self._torch
        imgs = [image.convert("RGB")]
        if multi_view:
            base = imgs[0]
            w, h = base.size
            short = min(w, h)
            for ratio in (0.85, 0.70):
                cw, ch = int(short * ratio), int(short * ratio)
                left, top = (w - cw) // 2, (h - ch) // 2
                imgs.append(base.crop((left, top, left + cw, top + ch)))
            # 水平翻转 TTA：消除珊瑚群体生长朝向带来的左右偏差
            imgs = imgs + [im.transpose(PILImage.FLIP_LEFT_RIGHT) for im in imgs]
        with torch.no_grad():
            xs = torch.stack([self._tf(im).to(self._device) for im in imgs])
            # 云端 fp16 BioCLIP：输入张量必须与权重 dtype 一致
            try:
                xs = xs.to(next(self._model.parameters()).dtype)
            except Exception:
                pass
            f = self._model.encode_image(xs)
            f = f / f.norm(dim=-1, keepdim=True)     # (N, D) 逐视角归一化
            f = f.mean(dim=0)                         # 多视角平均
            f = f / f.norm(dim=-1, keepdim=True)
        return f.cpu().numpy()

    def identify(self, image, genus_top: list[dict] | None = None,
                 restrict_genera: int = 3, topk: int = 5, site_key_species: list[str] | None = None,
                 genus_lock: bool = True) -> dict:
        if not self._ensure_model():
            # BioCLIP 不可用时，v14 端到端骨干仍可独立给出种级结论（无需文本特征）
            v14_only = {}
            try:
                v14_only = self.visual_probs(image)
            except Exception:
                v14_only = {}
            if not v14_only:
                return {"available": False, "reason": self._load_error or "模型不可用",
                        "level": "genus", "top1": None, "top5": []}
            name2sp = {s["scientificName"]: s for s in self.species}
            out = []
            for nm, p in sorted(v14_only.items(), key=lambda kv: -kv[1])[:topk]:
                sp = name2sp.get(nm)
                if not sp:
                    continue
                sp = dict(sp)
                sp.update({"confidence": round(float(p), 4),
                           "genusCn": GENUS_CN.get(sp["genus"], "")})
                out.append(sp)
            top1 = out[0] if out else None
            return {
                "available": True, "level": "species", "reliable": False,
                "certainty": "low", "top1": top1, "top5": out, "genusTop": [],
                "basis": ["v14 端到端微调骨干单路判定（BioCLIP 不可用，降级运行）"],
                "probeUsed": False, "v14Used": True,
                "note": (f"v14 骨干判定 {top1['scientificName']}，置信 {top1['confidence']:.0%}"
                         if top1 else "无有效候选"),
                "thresholds": {"accept": config.SPECIES_ACCEPT, "review": config.SPECIES_REVIEW},
            }
        import numpy as np
        import os
        emb = self.embed_image(image, multi_view=os.environ.get("CORAL_CLOUD_TTA", "1") != "0")

        # v14 端到端微调骨干（948 类，test top1≈0.60）：BioCLIP 之外的种级主判据。
        # 失败时静默降级为原三路融合，不阻断识别。
        v14_probs: dict[str, float] = {}
        v14_knn: dict[str, float] = {}
        v14_used = False
        try:
            v14_probs = self.visual_probs(image)
            if v14_probs:
                v14_knn = self._visual_knn_probs(image)
                v14_used = True
        except Exception:
            v14_probs, v14_knn, v14_used = {}, {}, False

        # 1) 属先验（沿用原有 34 属口径）
        g_logits = 100.0 * (self._genus_feat.cpu().numpy() @ emb)
        g_probs = np.array(_softmax(list(g_logits), t=1.0))
        g_order = np.argsort(-g_probs)
        genus_rank = [(self._genus_classes[i], float(g_probs[i])) for i in g_order]

        # 2) 候选属：模型给的 top-k ∪ 调用方给的属 ∪ 点位代表种所属属
        cand_genus = [g for g, _ in genus_rank[:restrict_genera]]
        if genus_top:
            for g in genus_top[:2]:
                name = g.get("genus") if isinstance(g, dict) else str(g)
                if name and name not in cand_genus:
                    cand_genus.append(name)
        key_species = set(site_key_species or [])

        # 属级锁定：属级模型 top1 足够可信时（≥0.5），把种级候选**锁定在该属内**，
        # 避免"属级说 Porites、种级却给 Echinopora"的自相矛盾。属级由分割+属分类
        # 模型给出，比 182 类种级探针更稳；二者一致时用户才不会觉得"识别不精准"。
        # 若属级 top1 置信度低（<0.5）或该属无候选种，则不锁，退回探针全库判别。
        locked_genus = None
        # 优先用调用方传入的属级结论（如分割/属分类模型）；
        # 没有外部属级结论时，退用本模块内部已算出的 genus_rank top1（同一 BioCLIP 属级分布），
        # 保证"展示的 genusTop[0]"与"种级 top1 的属"始终一致，消除两套结论打架。
        g0 = None
        if genus_top:
            g0 = genus_top[0]
        elif genus_rank:
            g0 = {"genus": genus_rank[0][0], "confidence": genus_rank[0][1]}
        if genus_lock and g0:
            gname = g0.get("genus") if isinstance(g0, dict) else str(g0)
            gconf = float(g0.get("confidence") or 0) if isinstance(g0, dict) else 0.0
            if gconf >= 0.5 and gname and self._by_genus.get(gname):
                locked_genus = gname

        # 探针（若有）：先算探针分布，它见过整个图鉴的种，能突破"属约束"
        probe_used = False
        probe_probs: dict[str, float] = {}
        probe_top_names: list[str] = []
        knn_probs: dict[str, float] = {}
        if self.load_probe():
            try:
                W = self._probe["W"]
                labels = list(self._probe["labels"])
                logits = W @ emb
                pp = np.array(_softmax(list(logits), t=1.0))
                order = np.argsort(-pp)
                probe_probs = {labels[i]: float(pp[i]) for i in order}
                probe_top_names = [labels[i] for i in order[:8]]
                knn_probs = self._knn_probs(emb)
                probe_used = True
            except Exception:
                probe_probs, probe_top_names, knn_probs = {}, [], {}

        name2idx = {sp["scientificName"]: i for i, sp in enumerate(self.species)}
        cand_idx = []
        if locked_genus:
            # 属级可信 → 候选锁定该属内的种；探针/区域先验仍参与属内的种间排序。
            # 这样属级与种级结论必然一致，消除"两套结论打架"。
            cand_idx = list(self._by_genus[locked_genus])
        elif probe_used:
            # 探针已在全图鉴类别上做过判别训练，硬性属约束反而会误杀正确物种，
            # 因此这里对**全部物种**打分，属/区域先验只作为软权重参与。
            cand_idx = list(range(len(self.species)))
        else:
            for g in cand_genus:
                cand_idx += self._by_genus.get(g, [])
            # 点位代表种即便属未进 top-k 也纳入（区域知识）
            for i, s in enumerate(self.species):
                if s["scientificName"] in key_species and i not in cand_idx:
                    cand_idx.append(i)
            for nm in probe_top_names:
                i = name2idx.get(nm)
                if i is not None and i not in cand_idx:
                    cand_idx.append(i)
            if not cand_idx:
                cand_idx = list(range(len(self.species)))

        # 3) 种打分：CLIP 相似度 + 区域先验 + 属先验
        S = self._text_feat[cand_idx] @ emb
        z = 100.0 * S
        p_clip = np.array(_softmax(list(z), t=1.0))
        genus_p = {g: p for g, p in genus_rank}
        scores = []
        for j, i in enumerate(cand_idx):
            sp = self.species[i]
            reg = self.prior.get(sp["scientificName"], {}) or {}
            pr = reg.get("prior")
            region_w = 0.55 + 0.45 * (pr if isinstance(pr, (int, float)) else 0.5)
            if sp["scientificName"] in key_species:
                region_w *= 1.35
            gp = genus_p.get(sp["genus"], 0.01)
            w = (0.35 + 0.65 * gp ** 0.5) if not probe_used else (0.75 + 0.25 * gp ** 0.5)
            scores.append(float(p_clip[j] * w * region_w))
        tot = sum(scores) or 1.0
        probs = [s / tot for s in scores]

        # 4) 三路融合：线性探针 + kNN 检索 + 零样本（权重来自验证集选择）
        if probe_used:
            w = self._fusion_weights()
            mixed = []
            for p, i in zip(probs, cand_idx):
                nm = self.species[i]["scientificName"]
                v = (w["zero"] * p
                     + w["probe"] * probe_probs.get(nm, 0.0)
                     + w["knn"] * knn_probs.get(nm, 0.0))
                # 点位代表种（区域知识）给一点加成
                if nm in key_species:
                    v *= 1.12
                mixed.append(v)
            s2 = sum(mixed) or 1.0
            probs = [p / s2 for p in mixed]

        # 4.5) v14 微调骨干融合：判别力最强的一路（端到端训练，948 类全覆盖），
        # 与上面的 BioCLIP 三路融合（零样本文本知识 + 老探针 + kNN）互补。
        # 权重 0.55/0.20/0.25：v14 主判据 + v14 特征库近邻 + 原 provenance 融合修正。
        if v14_used:
            mixed = []
            for j, i in enumerate(cand_idx):
                nm = self.species[i]["scientificName"]
                v = (0.55 * float(v14_probs.get(nm, 0.0))
                     + 0.20 * float(v14_knn.get(nm, 0.0))
                     + 0.25 * float(probs[j]))
                if nm in key_species:
                    v *= 1.12
                mixed.append(v)
            s2 = sum(mixed) or 1.0
            probs = [p / s2 for p in mixed]

        order = sorted(range(len(cand_idx)), key=lambda j: -probs[j])[:topk]
        out = []
        for j in order:
            sp = dict(self.species[cand_idx[j]])
            reg = self.prior.get(sp["scientificName"], {}) or {}
            sp.update({
                "confidence": round(float(probs[j]), 4),
                "genusCn": GENUS_CN.get(sp["genus"], ""),
                "regionRecords": reg.get("regionCount"),
                "regionPrior": reg.get("prior"),
                "acceptedName": (reg.get("worms") or {}).get("status"),
                "genusProb": round(float(genus_p.get(sp["genus"], 0)), 4),
            })
            out.append(sp)

        top1 = out[0] if out else None
        conf = top1["confidence"] if top1 else 0.0
        # 展示口径：top5 内相对占比。180 类全量 softmax 会把绝对概率摊到 0.x%，
        # 对用户没有信息量；top5 相对占比直接反映"判别是否分明"。
        t5 = [float(o.get("confidence") or 0) for o in out[:5]]
        t5sum = sum(t5) or 1.0
        for k, o in enumerate(out[:5]):
            o["displayConfidence"] = round(t5[k] / t5sum, 4)
        # ⚠️ 单候选种陷阱：属级锁定到只有 1 个收录种的属时，top5 归一化必然=1.0，
        # 会被误读为"100% 确定是这个种"。此时种间根本没有可比对象，
        # 展示置信应回退到属级置信（gconf），并在 note 里说明"该属仅收录 1 种"。
        single_candidate = locked_genus is not None and len(out) <= 1
        if single_candidate and top1 is not None:
            top1["displayConfidence"] = round(gconf, 4)
            top1["singleCandidateInGenus"] = True
        # —— 判别可靠性：用「领先幅度 margin」而非绝对概率 ——
        # 细粒度分类里 top1 绝对概率天然低（180 类摊薄），但它相对 top2 的领先
        # 才是"判别是否分明"的有效信号。margin = (top1-top2)/top1，越大越可信。
        top1_disp = (top1.get("displayConfidence") if top1 else 0.0) or 0.0
        top2_disp = (out[1].get("displayConfidence") if len(out) > 1 else 0.0) or 0.0
        margin = (top1_disp - top2_disp) / max(top1_disp, 1e-6)
        margin = min(1.0, max(0.0, margin))
        if top1 is not None:
            top1["margin"] = round(margin, 4)
        # 可靠：领先幅度明显(≥0.35) 或 top5 占比高(≥0.55)，且学名状态 OK，且非单候选
        margin_ok = (margin >= 0.35) or (top1_disp >= 0.55)
        reliable = (margin_ok
                    and (top1.get("acceptedName") in (None, "accepted"))
                    and not single_candidate)  # 单候选种无种间比较，不给高置信
        # 结论永远落到"种"：给出唯一的 top-1 判定 + 置信度，
        # 是否需要人工复核用 certainty / reliable 表达，而不是退回属级。
        if not top1:
            level = "genus"
        else:
            level = "species"
        certainty = ("high" if reliable else
                     "medium" if (margin >= 0.18 or top1_disp >= 0.38) else "low")
        top_genus = genus_rank[0] if genus_rank else (None, 0)
        basis = [
            f"BioCLIP 图像-文本相似度（{len(cand_idx)} 个候选种，{len(TEMPLATES)} 模板平均）",
            f"属先验：{top_genus[0]}（{top_genus[1]:.0%}）限制候选属为 {'/'.join(cand_genus)}",
            "区域先验：GBIF 在南海+珊瑚金三角的出现记录数（bbox −12~25N, 95~160E）",
        ]
        if locked_genus:
            basis.insert(1, f"属级锁定：属级模型 top1 {locked_genus} 置信 ≥50%，种级候选仅在该属内排序（保证属种一致）")
            if single_candidate:
                basis.insert(2, f"该属在图鉴中仅收录 1 个种，无种间比较；展示置信按属级 {gconf:.0%} 计，非种级 100%")
        if key_species:
            basis.append(f"点位代表种纳入候选（{len(key_species)} 个）")
        if v14_used:
            basis.insert(0, "v14 端到端微调骨干（948 类，统一索引训练，test top1≈60%）"
                            "主导种级判定，与 BioCLIP 三路融合互补修正")
        if probe_used:
            fw = self._fusion_weights()
            basis.insert(0, f"种级判定三路融合：线性探针 {fw['probe']:.0%} + "
                            f"近邻检索 {fw['knn']:.0%} + 零样本 {fw['zero']:.0%}"
                            f"（{_bank_size(self._probe)} 张标注图训练）")
        note = "模型不可用，未给出种级结论"
        if top1:
            show_conf = top1.get("displayConfidence") if top1.get("singleCandidateInGenus") else conf
            note = (f"本次判定为 {top1.get('nameCn') or top1['scientificName']}"
                    f"（{top1['scientificName']}），置信度 {show_conf:.0%}")
            if top1.get("singleCandidateInGenus"):
                note += "（该属仅收录 1 种，按属级置信计）"
            if certainty == "medium":
                note += f"；与次优种领先幅度 {margin:.0%}，判别中等，已生成复核工单"
            elif certainty == "low":
                note += f"；与次优种领先幅度仅 {margin:.0%}，种间判别不分明，建议人工复核"
        return {
            "available": True, "level": level, "reliable": reliable,
            "certainty": certainty,
            "top1": top1, "top5": out,
            "genusTop": [{"genus": g, "confidence": round(p, 4)} for g, p in genus_rank[:3]],
            "basis": basis, "probeUsed": probe_used, "v14Used": v14_used,
            "note": note,
            "thresholds": {"accept": config.SPECIES_ACCEPT, "review": config.SPECIES_REVIEW},
        }


_ID: SpeciesIdentifier | None = None


def identifier() -> SpeciesIdentifier:
    global _ID
    if _ID is None:
        _ID = SpeciesIdentifier()
    return _ID


# ---------------------------------------------------------------- 线性探针训练
def train_probe(X, y, labels: list[str], lam: float = 1.0) -> dict:
    """岭回归闭式解训练线性头（纯 numpy，几秒完成）。

    X: (N, D) L2 归一化嵌入；y: (N,) 类别下标；labels: 类别名列表
    返回 {"W": (C, D), "labels": [...], "acc": 训练集准确率}
    """
    import numpy as np
    X = np.asarray(X, dtype="float64")
    y = np.asarray(y, dtype="int64")
    C = len(labels)
    Y = np.zeros((len(y), C))
    Y[np.arange(len(y)), y] = 1.0
    D = X.shape[1]
    # 闭式：W = (X^T X + λI)^-1 X^T Y
    A = X.T @ X + lam * np.eye(D)
    W = np.linalg.solve(A, X.T @ Y).T
    pred = (X @ W.T).argmax(1)
    acc = float((pred == y).mean())
    np.savez(PROBE, W=W.astype("float32"), labels=np.array(labels, dtype=object))
    return {"W": W, "labels": labels, "trainAcc": round(acc, 4), "n": int(len(y))}
