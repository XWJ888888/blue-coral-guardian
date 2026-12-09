# -*- coding: utf-8 -*-
"""统一标注体系：把四个训练库对齐到一份索引，供所有训练脚本共用。

设计原则（确定性强、可复现）：
1. 一图一行，多任务字段并存（tasks 数组）：同一张图可同时服务 物种识别/场景判别/白化分级。
2. split 按 source_group（观测ID）分组哈希划分，杜绝同一观测多图跨 train/test 泄漏。
3. 质量分 score 为纯函数：blur/contrast/chroma 归一化加权，阈值显式。
4. 场景 scene 优先用真实坐标判定，其次 place 文本，判不出记 unknown（不臆造）。
5. 所有来源许可证落盘，缺的标记 license_missing，便于合规审查。

输出：
  DATA/annotations/unified_index.jsonl   统一索引（一图一行）
  DATA/annotations/schema.md             字段规范
  DATA/annotations/report.json           统计报告
"""
import json, re, hashlib, time, sys
from pathlib import Path
from collections import Counter, defaultdict

try:
    import cv2, numpy as np
except ImportError:
    cv2 = None; np = None

ROOT = Path("D:/blue-coral-guardian")
OUT = ROOT / "DATA/annotations"
OUT.mkdir(parents=True, exist_ok=True)
IMG_EXT = {".jpg", ".jpeg", ".png", ".tif", ".tiff"}
SPLIT_RATIO = {"train": 80, "val": 10, "test": 10}

SCENE_KW = {
    "red_sea": ["red sea", "eilat", "aka", "sinai", "jordan", "hurghada", "sharm"],
    "gbr": ["great barrier", "queensland", "coral sea", "cairns", "townsville"],
    "indo_pacific": ["indo pacific", "indonesia", "raja ampat", "bali", "philippines",
                     "palau", "fiji", "papua", "cook islands", "new caledonia",
                     "solomon", "vanuatu", "maldives", "seychelles", "okinawa", "japan",
                     "bunaken", "karimunjawa", "comomo", "komodo", "lembeh", "sulawesi"],
    "caribbean": ["caribbean", "belize", "curacao", "curaçao", "bahamas", "florida",
                  "bonaire", "aruba", "jamaica", "cuba", "mexico", "cozumel", "curacao"],
    "aquarium": ["aquarium", "tank", "captive", "reef tank"],
}
def scene_from_text(text):
    t = (text or "").lower()
    for k, kws in SCENE_KW.items():
        if any(w in t for w in kws): return k
    return "unknown"
def scene_from_coords(lat, lng):
    try: lat = float(lat); lng = float(lng)
    except (TypeError, ValueError): return "unknown"
    if 12 <= lat <= 30 and 32 <= lng <= 45:      return "red_sea"
    if 9 <= lat <= 28 and -98 <= lng <= -59:     return "caribbean"
    if -32 <= lat <= -10 and 142 <= lng <= 158:  return "gbr"
    if -30 <= lat <= 26 and 30 <= lng <= 180:    return "indo_pacific"
    if -20 <= lat <= 30 and -120 <= lng <= -75:  return "east_pacific"
    return "unknown"
def resolve_scene(text, lat="", lng=""):
    s = scene_from_coords(lat, lng)
    return s if s != "unknown" else scene_from_text(text)
def json_default(o):
    """把 numpy 标量转 Python 原生类型，杜绝 JSON 序列化失败。"""
    if hasattr(o, "item"):
        try: return o.item()
        except Exception: pass
    return str(o)

def analyze_image(path):
    """一次解码同时产出质量分与 dhash；所有数值显式转 Python 原生类型。"""
    if cv2 is None: return None, ""
    try:
        a = cv2.imread(str(path), cv2.IMREAD_COLOR)
        if a is None: return None, ""
        h, w = a.shape[:2]
        g = cv2.cvtColor(a, cv2.COLOR_BGR2GRAY)
        sg = cv2.resize(g, (9, 8)).astype(np.float32)
        dh = "".join("1" if sg[i,j] > sg[i,j+1] else "0" for i in range(8) for j in range(8))
        if min(h, w) < 200:
            return {"blur": 0.0, "contrast": 0.0, "chroma": 0.0, "size": [int(w), int(h)],
                    "score": 0.0, "low": True}, dh
        blur = float(cv2.Laplacian(g, cv2.CV_64F).var())
        contrast = float(g.std())
        small = cv2.resize(a, (64, 64)).astype(np.float32)
        chroma = float((small.max(axis=2) - small.min(axis=2)).mean())
        # 纯函数质量分：模糊对数缩放 + 对比度 + 色彩，归一化到 0-1
        s_blur = min(1.0, float(np.log1p(blur)) / float(np.log1p(500)))
        s_con = min(1.0, contrast / 60)
        s_chr = min(1.0, chroma / 60)
        score = float(round(0.5*s_blur + 0.3*s_con + 0.2*s_chr, 3))
        return {"blur": round(blur,1), "contrast": round(contrast,1),
                "chroma": round(chroma,1), "size": [int(w), int(h)],
                "score": score, "low": bool(score < 0.3)}, dh
    except Exception:
        return None, ""
def split_of(key):
    h = hashlib.sha1(key.encode("utf-8")).digest()
    v = int.from_bytes(h[:4], "big") % 100
    if v < SPLIT_RATIO["train"]: return "train"
    if v < SPLIT_RATIO["train"] + SPLIT_RATIO["val"]: return "val"
    return "test"
def uid_of(lib, rel):
    return hashlib.sha1(f"{lib}|{rel}".encode("utf-8")).hexdigest()[:16]
def load_jsonl(p):
    rows = []
    if not p.exists(): return rows
    with p.open(encoding="utf-8", errors="ignore") as f:
        for line in f:
            line = line.strip()
            if not line: continue
            try: rows.append(json.loads(line))
            except Exception: pass
    return rows
def obs_id_from_id(v):
    m = re.search(r"(?:inat|gbif)_(\d+)_(\d+)", str(v or ""))
    return m.group(1) if m else ""

records = []
stat = Counter()

def add(lib, path, species, *, tasks, source_group="", scene="unknown", turbidity="",
        grade="", severity=None, official=False, threat="", group="",
        src="", license="", url="", place="", lat="", lng="", needs_review=False,
        quality=None, dhash_val=None):
    rel = str(path.relative_to(ROOT))
    sg = source_group or uid_of(lib, rel)
    rec = {
        "uid": uid_of(lib, rel), "library": lib, "file": str(path),
        "species": species or "", "genus": (species or "").split("_")[0].replace(" ", "_"),
        "tasks": tasks, "split": split_of(f"{lib}|{species}|{sg}"),
        "scene": scene, "turbidity": turbidity,
        "health": {"grade": grade, "severity": severity, "official": official} if grade else {},
        "predator": {"threat": threat, "group": group} if threat else {},
        "provenance": {"src": src, "license": license, "url": url, "place": place,
                       "lat": lat, "lng": lng, "license_missing": not bool(license)},
        "flags": {"needs_review": needs_review, "dedup_hash": dhash_val or ""},
        "quality": quality or {},
    }
    records.append(rec); stat[lib] += 1

# 图片分析结果缓存：重跑时复用，避免重复解码 4.5 万张图
CACHE = OUT / "_image_cache.json"
_img_cache = {}
if CACHE.exists():
    try: _img_cache = json.loads(CACHE.read_text(encoding="utf-8"))
    except Exception: _img_cache = {}

def cached_analyze(path):
    key = str(path.relative_to(ROOT))
    if key in _img_cache:
        v = _img_cache[key]
        return v.get("q"), v.get("dh", "")
    q, dh = analyze_image(path)
    _img_cache[key] = {"q": q, "dh": dh}
    return q, dh

# ---------- 1. 种类库 ----------
t0 = time.time()
SP = ROOT / "CODE/data/species_corpus"
print("[1/5] species corpus ...", flush=True)
for d in sorted(SP.iterdir()):
    if not d.is_dir() or d.name.startswith("_"): continue
    species = d.name
    meta = {}
    for m in load_jsonl(d / "meta.jsonl"):
        key = m.get("id", "")
        for part in re.findall(r"\d+", key):
            meta[part] = m
    for p in list(d.glob("*.jpg")) + list(d.glob("*.png")):
        stem = p.stem
        m = meta.get(stem, {})
        place = m.get("place", "") or ""
        lat = m.get("lat", "") or m.get("latitude", "")
        lng = m.get("lng", "") or m.get("longitude", "")
        scene = resolve_scene(place, lat, lng)
        src_map = {"iNaturalist": "inat", "GBIF": "gbif", "inat": "inat", "gbif": "gbif"}
        src = src_map.get(m.get("src", ""), (m.get("src", "") or "").lower())
        q, dh = cached_analyze(p)
        tasks = ["species_id"]
        if scene != "unknown": tasks.append("scene")
        add("species", p, species, tasks=tasks, source_group=stem, scene=scene,
            src=src, license=m.get("license", "") or "",
            url=m.get("url", "") or "", place=place, lat=lat, lng=lng,
            quality=q, dhash_val=dh)
print(f"  done {stat['species']} imgs, {time.time()-t0:.0f}s", flush=True)

# ---------- 2. 白化库 ----------
t0 = time.time()
BL = ROOT / "DATA/bleach_grade_v1"
print("[2/5] bleach grade ...", flush=True)
for r in load_jsonl(BL / "manifest.jsonl"):
    if r.get("action") in ("reject", "quarantine"): continue
    p = Path(r.get("clean_path") or r.get("origin_path") or "")
    if not p.is_absolute(): p = ROOT / p
    if not p.exists(): continue
    grade = r.get("grade", "")
    if not grade: continue
    add("bleach", p, r.get("taxon", ""), tasks=["bleach_grade"],
        source_group=str(r.get("id", "") or r.get("origin_path", "")),
        scene=r.get("scene", "") or "unknown",
        grade=grade, severity=r.get("severity"), official=bool(r.get("official")),
        src=r.get("source", "") or "", license=r.get("license", "") or "",
        url=r.get("url", "") or "", needs_review=bool(r.get("needs_review")),
        quality={"blur": r.get("blur")} if r.get("blur") is not None else None)
print(f"  done {stat['bleach']} imgs, {time.time()-t0:.0f}s", flush=True)

# ---------- 3. 天敌库 ----------
t0 = time.time()
PR = ROOT / "DATA/predator_library"
print("[3/5] predator ...", flush=True)
for r in load_jsonl(PR / "manifest.jsonl"):
    p = Path(r.get("file", ""))
    if not p.exists(): continue
    add("predator", p, r.get("species", ""), tasks=["predator_id"],
        source_group=str(r.get("id", "") or r.get("hash", "")),
        threat=r.get("threat", "") or "", group=r.get("group", "") or "",
        src=r.get("source", "") or "", license=r.get("license", "") or "",
        url=r.get("url", "") or "")
print(f"  done {stat['predator']} imgs, {time.time()-t0:.0f}s", flush=True)

# ---------- 4. 底栖库 ----------
t0 = time.time()
BE = ROOT / "DATA/benthic_library"
print("[4/5] benthic ...", flush=True)
for r in load_jsonl(BE / "manifest.jsonl"):
    p = Path(r.get("file", ""))
    if not p.exists(): continue
    add("benthic", p, r.get("species", ""), tasks=["benthic_id"],
        source_group=str(r.get("id", "") or r.get("hash", "")),
        src=r.get("source", "") or "", license=r.get("license", "") or "",
        url=r.get("url", "") or "")
print(f"  done {stat['benthic']} imgs, {time.time()-t0:.0f}s", flush=True)

# ---------- 5. 高质量多场景库 ----------
t0 = time.time()
HQ = ROOT / "DATA/hq_scene_corpus"
print("[5/5] hq scene ...", flush=True)
for r in load_jsonl(HQ / "manifest.jsonl"):
    p = Path(r.get("file", ""))
    if not p.exists(): continue
    add("hq_scene", p, r.get("species", ""), tasks=["species_id", "scene", "turbidity"],
        source_group=re.sub(r"_\d+_.*", "", p.stem),
        scene=r.get("scene", "") or "unknown", turbidity=r.get("turbidity", "") or "",
        src=r.get("src", "") or "", license=r.get("license", "") or "",
        place=r.get("place", "") or "", lat=r.get("lat", "") or "", lng=r.get("lng", "") or "",
        quality=r.get("quality"))
print(f"  done {stat['hq_scene']} imgs, {time.time()-t0:.0f}s", flush=True)

# ---------- 去重与写出 ----------
seen = set(); dedup = 0
for r in records:
    h = r["flags"].get("dedup_hash")
    if h and h in seen:
        r["flags"]["duplicate"] = True; dedup += 1
    elif h:
        seen.add(h)
    if not h:
        r["flags"]["duplicate"] = False

idx = OUT / "unified_index.jsonl"
with idx.open("w", encoding="utf-8") as f:
    for r in records:
        f.write(json.dumps(r, ensure_ascii=False, default=json_default) + "\n")

# 字段规范
schema = """# 统一标注规范（unified_index.jsonl）

一图一行，四库对齐。所有训练脚本统一读取本文件，不再各自扫描目录。

## 顶层字段
| 字段 | 含义 | 取值 |
|---|---|---|
| uid | 全局唯一ID | sha1(library|相对路径)[:16] |
| library | 来源库 | species / bleach / predator / benthic / hq_scene |
| file | 图片绝对路径 | — |
| species | 物种学名（下划线分隔） | 如 Acropora_millepora |
| genus | 属名 | 物种名首段 |
| tasks | 该图可服务的任务 | species_id / bleach_grade / predator_id / benthic_id / scene / turbidity |
| split | 确定性划分 | train(80%) / val(10%) / test(10%) |
| scene | 真实海域 | indo_pacific / caribbean / gbr / red_sea / east_pacific / aquarium / unknown |
| turbidity | 水体浑浊度 | clear / turbid |
| health | 白化标注 | {grade, severity, official} |
| predator | 天敌标注 | {threat, group} |
| provenance | 来源合规 | {src, license, url, place, lat, lng, license_missing} |
| flags | 标记 | {needs_review, dedup_hash, duplicate} |
| quality | 质量 | {blur, contrast, chroma, size, score, low} |

## 关键规则
1. **划分防泄漏**：split = sha1(library|species|source_group) 取模。source_group 优先用观测ID，
   同一观测的多张图必落在同一集合；缺失时退化为图片自身ID。比例 80/10/10，确定性可复现。
2. **质量分 score**：纯函数 = 0.5*min(1,log1p(blur)/log1p(500)) + 0.3*min(1,contrast/60)
   + 0.2*min(1,chroma/60)。score<0.3 记 low=true，训练时建议过滤。
3. **场景判定**：先用真实经纬度框定海域，判不出再用 place 文本关键词，仍判不出记 unknown。
   绝不臆造场景标签。
4. **多任务复用**：一张图可同时进入多个任务的训练集，用 tasks 数组声明，避免重复建库。
5. **合规**：license 缺失记 license_missing=true；aquarium（水族缸）场景不用于野外识别训练。

## 训练脚本接入示例
```python
import json
rows = [json.loads(l) for l in open('DATA/annotations/unified_index.jsonl', encoding='utf-8')]
train = [r for r in rows if r['split']=='train' and 'species_id' in r['tasks']
         and not r['quality'].get('low') and not r['flags'].get('duplicate')]
```
"""
(OUT / "schema.md").write_text(schema, encoding="utf-8")

report = {
    "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
    "total": len(records),
    "by_library": dict(stat),
    "duplicates_flagged": dedup,
    "split": dict(Counter(r["split"] for r in records)),
    "scene": dict(Counter(r["scene"] for r in records)),
    "task_coverage": dict(Counter(t for r in records for t in r["tasks"])),
    "license_missing": sum(1 for r in records if r["provenance"]["license_missing"]),
    "quality_low": sum(1 for r in records if r["quality"].get("low")),
    "index": str(idx),
}
(OUT / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2, default=json_default), encoding="utf-8")
CACHE.write_text(json.dumps(_img_cache, ensure_ascii=False, default=json_default), encoding="utf-8")
print("DONE", json.dumps(report, ensure_ascii=False, default=json_default), flush=True)
