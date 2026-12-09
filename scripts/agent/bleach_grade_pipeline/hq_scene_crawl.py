# -*- coding: utf-8 -*-
"""高质量水下多场景抓取：画质闸门 + 水下判定 + 浑浊度/场景标注。
来源：iNaturalist(CC, 地点/描述字段) + GBIF(CC, locality/waterBody)。
输出：DATA/hq_scene_corpus/{species}/ 带 manifest.jsonl（场景标签+质量分）。
分批55分钟断点续跑；与均衡补抓脚本并行不冲突（独立目录+独立状态）。
"""
import io as _io, json, time, threading, random, re, os
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor, as_completed
import numpy as np
import cv2
import requests
from PIL import Image

ROOT = Path("D:/blue-coral-guardian")
OUT = ROOT / "DATA/hq_scene_corpus"
OUT.mkdir(parents=True, exist_ok=True)
STATE = ROOT / "logs/_hq_scene_state.json"
LOG = ROOT / "logs/_hq_scene_crawl.log"
UA = {"User-Agent": "blue-coral-guardian/1.0 (research; CC-licensed coral corpus)"}
INAT = "https://api.inaturalist.org/v1/observations"
GBIF = "https://api.gbif.org/v1"
CAP_PER_SP = 40          # 每类目标高质量图上限
BATCH_SEC = 55 * 60
MIN_SIDE = 240           # 高质量：最短边（iNat medium 约280px）
MIN_BLUR = 40.0          # Laplacian方差阈值（拒糊图）
MAX_WORKERS_SP = 5
MAX_WORKERS_DL = 12

log_f = LOG.open("a", encoding="utf-8", buffering=1)
def log(*a):
    s = time.strftime("%H:%M:%S") + " " + " ".join(str(x) for x in a)
    print(s, flush=True); log_f.write(s + "\n")

# ---- 单实例互斥锁：已有存活实例时直接退出，防重复启动 ----
LOCK = ROOT / "logs/_hq_scene.lock"
def _pid_alive(pid):
    try:
        import ctypes
        h = ctypes.windll.kernel32.OpenProcess(0x1000, False, int(pid))
        if h: ctypes.windll.kernel32.CloseHandle(h); return True
    except Exception: pass
    return False
if LOCK.exists():
    try:
        old = int(LOCK.read_text().strip() or 0)
        if old and old != os.getpid() and _pid_alive(old):
            log(f"已有实例 PID={old} 运行中，本实例退出")
            raise SystemExit(0)
    except SystemExit: raise
    except Exception: pass
LOCK.write_text(str(os.getpid()), encoding="utf-8")

z = np.load(ROOT / "logs/models/visual/species_visual_probe_v9.npz", allow_pickle=True)
species = [str(x) for x in z["labels"]]

state = json.loads(STATE.read_text(encoding="utf-8")) if STATE.exists() else {"done": [], "new": 0}
done = set(state["done"])
new_count = {"n": state.get("new", 0)}
lock = threading.Lock()
BATCH_START = time.time()
manifest_f = (OUT / "manifest.jsonl").open("a", encoding="utf-8", buffering=1)
have_hash = set()
# 载入已有哈希
for f in (OUT).glob("*/*.jpg"):
    try:
        a = np.asarray(Image.open(f).convert("L").resize((9,8)))
        have_hash.add("".join("1" if a[r,c]>a[r,c+1] else "0" for r in range(8) for c in range(8)))
    except Exception:
        pass

def out_of_time(): return time.time() - BATCH_START > BATCH_SEC

def save():
    state["done"] = sorted(done); state["new"] = new_count["n"]
    STATE.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")

def is_specimen_card(img, fname=""):
    if re.search(r"gb[if]?2?_24338\d{4,}", fname or ""):
        return True
    try:
        a = np.asarray(img.convert("RGB").resize((128, 128)), dtype=np.float32)
        br = a.mean(axis=2)
        sat = float((a.max(axis=2) - a.min(axis=2)).mean())
        light = float((br > 150).mean())
        bright = float(br.mean())
        if not (sat < 20 and light > 0.50 and bright > 120):
            return False
        gray = cv2.cvtColor(a.astype(np.uint8), cv2.COLOR_RGB2GRAY)
        med = float(np.median(gray))
        uniform = float((np.abs(gray.astype(np.float32) - med) < 12).mean())
        edge = float((cv2.Canny(gray, 50, 150) > 0).mean())
        return float(gray.std()) < 45 and (uniform > 0.25 or edge < 0.25)
    except Exception:
        return False

def quality_stats(img):
    if is_specimen_card(img):
        return None
    a = np.asarray(img.convert("RGB"))
    h, w = a.shape[:2]
    if min(h, w) < MIN_SIDE: return None
    if max(h, w) / min(h, w) > 2.2: return None
    gray = cv2.cvtColor(a, cv2.COLOR_RGB2GRAY)
    blur = float(cv2.Laplacian(gray, cv2.CV_64F).var())
    if blur < MIN_BLUR: return None
    # 降采样算色度/亮度/水下指示
    s = cv2.resize(a, (64, 64)).astype(np.float32)
    mx, mn = s.max(axis=2), s.min(axis=2)
    chroma = float((mx - mn).mean())
    bright = float(s.mean())
    r, g, b = s[:,:,0], s[:,:,1], s[:,:,2]
    blue_ratio = float(((b > r + 8) & (b > g)).mean())
    green_ratio = float(((g > r + 10) & (g > b)).mean())
    # 排除白底文档/标本照：高亮白底占比 + 低饱和（与分库判据一致）
    white = float((s.mean(axis=2) > 200).mean())  # 逐像素白底占比
    if white > 0.60 or (white > 0.45 and chroma < 32):
        return None
    # 排除纯白/过曝与近黑图
    if bright > 245 or bright < 25:
        return None
    contrast = float(gray.std())
    turbidity = "turbid" if (contrast < 45 and chroma < 42) else "clear"
    return {"blur": round(blur,1), "chroma": round(chroma,1),
            "bright": round(bright,1), "blue_ratio": round(blue_ratio,3),
            "green_ratio": round(green_ratio,3), "contrast": round(contrast,1),
            "turbidity": turbidity, "size": [w,h]}

SCENE_KW = {
    "red_sea": ["red sea", "eilat", "aka", "sinai", "jordan"],
    "gbr": ["great barrier", "queensland", "coral sea"],
    "indo_pacific": ["indo pacific", "indonesia", "raja ampat", "bali", "philippines", "palau", "fiji"],
    "caribbean": ["caribbean", "belize", "curaçao", "curacao", "bahamas", "florida keys"],
    "aquarium": ["aquarium", "tank", "captive", "reef tank"],
}
def scene_from_text(*texts):
    t = " ".join(str(x) or "" for x in texts).lower()
    for k, kws in SCENE_KW.items():
        if any(w in t for w in kws): return k
    return "unknown"

def scene_from_coords(lat, lng):
    """用真实经纬度推断海域，解决 place_guess 过于模糊导致 79% unknown。"""
    try:
        lat = float(lat); lng = float(lng)
    except (TypeError, ValueError):
        return "unknown"
    if 12 <= lat <= 30 and 32 <= lng <= 45:      return "red_sea"
    if 9 <= lat <= 28 and -98 <= lng <= -59:     return "caribbean"
    if -32 <= lat <= -10 and 142 <= lng <= 158:  return "gbr"
    if -30 <= lat <= 26 and 30 <= lng <= 180:    return "indo_pacific"
    if -20 <= lat <= 30 and -120 <= lng <= -75:  return "east_pacific"
    return "unknown"

def resolve_scene(text, lat=None, lng=None):
    s = scene_from_coords(lat, lng)
    return s if s != "unknown" else scene_from_text(text)

LICENSE_URL = {
    "cc0": "http://creativecommons.org/publicdomain/zero/1.0/legalcode",
    "pdm": "http://creativecommons.org/publicdomain/zero/1.0/legalcode",
    "cc-by": "http://creativecommons.org/licenses/by/4.0/legalcode",
    "cc-by-sa": "http://creativecommons.org/licenses/by-sa/4.0/legalcode",
    "cc-by-nc": "http://creativecommons.org/licenses/by-nc/4.0/legalcode",
    "cc-by-nc-sa": "http://creativecommons.org/licenses/by-nc-sa/4.0/legalcode",
}
def license_url(code):
    c = (code or "").strip().lower()
    if not c: return ""
    if c.startswith("http"): return c
    return LICENSE_URL.get(c, c)

def collect_inat(sp, need):
    out = []
    try:
        r = requests.get(INAT, params={"taxon_name": sp, "photos": "true",
            "license": "cc,cc-by,cc-by-sa,cc-by-nc,cc-by-nc-sa,cc0,pdm",
            "per_page": 200, "order_by": "id", "order": "desc"}, headers=UA, timeout=25).json()
        for o in r.get("results", [])[:max(80, need*3)]:
            place = (o.get("place_guess") or "") + " " + (o.get("description") or "")
            # 关键修复：iNat 坐标在 location 字段（非 latitude/longitude），格式 "lat,lng"
            loc = o.get("location") or ""
            lat = lng = ""
            if loc:
                bits = str(loc).split(",")
                if len(bits) == 2: lat, lng = bits[0].strip(), bits[1].strip()
            scene = resolve_scene(place + " " + (o.get("uri", "") or ""), lat, lng)
            if scene == "aquarium": continue   # 用户要求水下，排除水族缸
            # 关键修复：许可证在 license_code（obs 与 photo 均有），非 license
            lic = o.get("license_code") or ""
            for ph in o.get("photos", [])[:2]:
                u = ph.get("url", "").replace("square", "medium")  # large源在本环境极慢，medium约280px仍满足MIN_SIDE
                if u:
                    out.append({"sp": sp, "url": u, "id": f"hq_inat_{o['id']}_{ph.get('id','x')}",
                                "src": "inat", "scene": scene, "place": place[:100],
                                "license": license_url(lic or ph.get("license_code") or ""),
                                "lat": lat, "lng": lng, "raw_text": place[:200]})
    except Exception: pass
    return out

def collect_gbif(sp, need):
    out = []
    try:
        m = requests.get(f"{GBIF}/species/match", params={"name": sp}, headers=UA, timeout=20).json()
        tk = m.get("usageKey")
        if not tk: return out
        r = requests.get(f"{GBIF}/occurrence/search", params={"taxonKey": tk,
            "mediaType": "StillImage", "limit": min(300, max(100, need*3))},
            headers=UA, timeout=30).json()
        for o in r.get("results", []):
            bor = str(o.get("basisOfRecord") or "").upper()
            if "PRESERVED" in bor or "FOSSIL" in bor:
                continue  # 跳过保存标本，保留水下真实场景
            lic = o.get("license") or ""
            if "creativecommons" not in lic and "publicdomain" not in lic: continue
            txt = " ".join(str(o.get(k) or "") for k in ("locality","waterBody","country","stateProvince"))
            scene = resolve_scene(txt, o.get("decimalLatitude"), o.get("decimalLongitude"))
            if scene == "aquarium": continue
            for md in o.get("media", [])[:2]:
                u = md.get("identifier") or ""
                if u and md.get("type") == "StillImage":
                    out.append({"sp": sp, "url": u, "id": f"hq_gbif_{o.get('key')}_{md.get('key','x')}",
                                "src": "gbif", "scene": scene, "place": txt[:100],
                                "license": lic, "raw_text": txt[:200]})
    except Exception: pass
    return out

def process_species(sp):
    spd = sp.replace(" ", "_")
    d = OUT / spd; d.mkdir(parents=True, exist_ok=True)
    have = len(list(d.glob("*.jpg")))
    need = CAP_PER_SP - have
    if need <= 0: return spd, 0, "enough"
    cands = []
    with ThreadPoolExecutor(max_workers=2) as ex:
        for f in as_completed([ex.submit(collect_inat, sp, need), ex.submit(collect_gbif, sp, need)]):
            try: cands.extend(f.result())
            except Exception: pass
    if not cands: return spd, 0, "empty"
    random.shuffle(cands)
    def work(c):
        with lock:
            if len(list(d.glob("*.jpg"))) >= CAP_PER_SP: return None
        try:
            r = requests.get(c["url"], headers=UA, timeout=20)
            if r.status_code != 200 or len(r.content) < 12000: return None
            im = Image.open(_io.BytesIO(r.content)).convert("RGB")
            if is_specimen_card(im, c.get("id", "")):
                return None
            q = quality_stats(im)
            if not q: return None
            a = np.asarray(im.convert("L").resize((9,8)))
            h = "".join("1" if a[i,j]>a[i,j+1] else "0" for i in range(8) for j in range(8))
            with lock:
                if h in have_hash: return None
                have_hash.add(h)
            p = d / (c["id"] + ".jpg")
            im.save(p, format="JPEG", quality=90)
            rec = {"file": str(p), "species": sp, "src": c["src"], "license": c["license"],
                   "scene": c["scene"], "place": c["place"], "turbidity": q["turbidity"],
                   "lat": c.get("lat", ""), "lng": c.get("lng", ""),
                   "quality": {k:q[k] for k in ("blur","chroma","bright","contrast","blue_ratio","green_ratio","size")}}
            manifest_f.write(json.dumps(rec, ensure_ascii=False) + "\n")
            return c
        except Exception:
            return None
    added = 0
    with ThreadPoolExecutor(max_workers=MAX_WORKERS_DL) as ex:
        for r in ex.map(work, cands[:max(60, need*3)]):
            if r: added += 1
            # 不提前 break：避免已提交任务继续落盘但未被计数
    return spd, added, "ok"

# 常见种优先：按iNat候选量降序，且不重复探测已知稀少种
COMMON_HINT = [
    "Acropora millepora","Pocillopora damicornis","Acropora cervicornis","Acropora palmata",
    "Porites astreoides","Montipora capitata","Montipora digitata","Acropora tenuis",
    "Pocillopora verrucosa","Stylophora pistillata","Porites lobata","Acropora formosa",
    "Montastraea cavernosa","Orbicella faveolata","Favia fragum","Diploria labyrinthiformis",
    "Echinopora lamellosa","Turbinaria mesenterina","Galaxea fascicularis","Platygyra daedalea",
]
def is_common(sp):
    return sp in COMMON_HINT
rare_skip = {"Acanthastrea_amakusensis","Acanthastrea_echinata","Acanthastrea_hemprichii"}
targets = ([s for s in COMMON_HINT if s.replace(" ","_") not in done] +
           [s for s in species if s.replace(" ","_") not in done and s not in COMMON_HINT and s.replace(" ","_") not in rare_skip])
processed = 0; batch_new = 0
for sp in targets:
    if out_of_time() or processed >= 200: break
    processed += 1
    name, added, status = process_species(sp)
    new_count["n"] += added; batch_new += added
    done.add(sp.replace(" ","_"))
    save()
    log(f"[hq {processed}] {name}: +{added} ({status}) 批新增{batch_new}")
save()
log(f"=== BATCH END 处理{processed}类 批新增{batch_new} 累计{new_count['n']} ===")
print(json.dumps({"processed": processed, "batch_new": batch_new, "total": new_count["n"]}))
