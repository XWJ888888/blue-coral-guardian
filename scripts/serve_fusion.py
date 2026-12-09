"""
融合推理服务（Model A 分割 + Model B 属识别）
================================================================
一次请求返回项目真正需要的两类结论：

  1. 覆盖率类（Model A · 语义分割）
     活珊瑚% / 白化珊瑚% / 死亡珊瑚% / 藻类覆盖% / 沙砾底质% / 海草%
     + 珊瑚总覆盖、白化占比、各类明细

  2. 是什么珊瑚（Model B · 属分类）
     从分割结果中取出「硬珊瑚」像素区域 → 裁剪主体 → 局属分类
     （Model B 未训练时自动跳过，不影响覆盖率输出）

  3. 可信度
     每个结论带置信度；低置信度标记 needReview；固定输出使用边界声明。

融合的价值：Model B 只在 Model A 判定为珊瑚的像素上运行，
输入更干净（背景已剔除），因此精度天然高于整图分类。

用法：
    python serve_fusion.py --port 8000
    curl -F "file=@a.jpg" http://127.0.0.1:8000/analyze
"""
import argparse
import base64
import io
import json
import os          # P16：读取 DISABLE_BLEACH_CONSENSUS（缺失会导致 init() 抛 NameError）
import time
from pathlib import Path

import numpy as np
import torch
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent

# 本地可选配置：从 CODE/.env 读取环境变量（文件已被 .gitignore 忽略，密钥不进仓库）
# 仅在本进程尚未显式设置对应变量时注入，方便本地启用 DeepSeek 等增强层。
def _load_local_dotenv():
    _f = ROOT / ".env"
    if not _f.exists():
        return
    try:
        for _line in _f.read_text(encoding="utf-8").splitlines():
            _line = _line.strip()
            if not _line or _line.startswith("#") or "=" not in _line:
                continue
            _k, _v = _line.split("=", 1)
            _k, _v = _k.strip(), _v.strip().strip('"').strip("'")
            if _k and _k not in os.environ:
                os.environ[_k] = _v
    except Exception:
        pass

_load_local_dotenv()

SEG_DIR = ROOT / "weights" / "segformer_coralscapes"
SEG_DIR_INV = ROOT / "weights" / "segformer_coralscapes_degradinv"
SPECIES_CKPT = ROOT / "weights" / "species_ip" / "best.pt"
# 珊瑚个体计数权重（P3 附加能力，YOLOv9c）。缺失时服务照常工作，只是少一个附加字段。
COUNT_CKPT = ROOT / "weights" / "yolo_coral" / "best.pt"
# 白化状态分类模型（全图级）。
# ⚠️ 实测：分割模型（Model A）的白化像素占比在第三方数据上 AUC 仅 0.46（无效），
#    因此「白化程度」必须由分类模型给出，不能用 cover.bleachedPct。
#    优先级：bleaching_all（旧域+新域合并，三域最优）> bleaching_ip > bleaching
BLEACH_DIRS = ["bleaching_all", "bleaching_ip", "bleaching"]

try:
    from fastapi import FastAPI, File, UploadFile, HTTPException, Form, Request
    from fastapi.middleware.cors import CORSMiddleware
    from fastapi.responses import JSONResponse, FileResponse, Response
    import uvicorn
except ImportError:
    raise SystemExit("缺少依赖：python -m pip install fastapi uvicorn python-multipart")

import sys
sys.path.insert(0, str(Path(__file__).resolve().parent))
from segment_coral import CoralSegmenter, functional_group, GROUP_CN  # noqa: E402
from uw_enhance import enhance  # noqa: E402
from check_capture_quality import metrics as quality_metrics, verdict as quality_verdict, \
    DEFAULT_THRESHOLDS  # noqa: E402
from climate_context import context_for as climate_context  # noqa: E402
try:
    from noaa_live import context_for as noaa_live_context  # noqa: E402
except Exception:                                            # noqa: BLE001
    noaa_live_context = None
from climate_site_profile import profile_for as climate_profile_for  # noqa: E402


def climate_anywhere(lat, lon, year=None):
    """统一气候入口：NOAA 实时查询（任意经纬度）优先，失败回退本地缓存。

    旧的 climate_context 只覆盖仙本那小网格；noaa_live 对用户自定位的任意
    坐标实时拉 NOAA CRW / 卫星 SST，网格外也能出结论。返回结构兼容。
    """
    if noaa_live_context is not None:
        try:
            r = noaa_live_context(lat, lon, year)
            if r and r.get("ok"):
                return r
        except Exception:                                    # noqa: BLE001
            pass
    return climate_context(lat, lon, year)
from restoration_priority import assess as assess_restoration  # noqa: E402
# 编排中枢（置信度驱动的动态调度 + VLM 二次判读）。可选叠加，不改既有端点。
try:
    from orchestrator import CoralOrchestrator, VLMReviewer, backend_status as orch_status  # noqa: E402
    ORCHESTRATOR = CoralOrchestrator(VLMReviewer())
except Exception as _oe:                  # 编排层异常不影响主服务
    ORCHESTRATOR = None
    orch_status = lambda: {"orchestrator": "unavailable", "error": str(_oe)}
    print(f"[编排] 编排中枢不可用：{type(_oe).__name__}: {_oe}")

# 珊瑚图鉴数据库（SQLite）：图鉴数据的唯一真源，支持上传/编辑/导出，见 scripts/coral_catalog.py
try:
    import coral_catalog as CORAL_DB
    CORAL_DB.init()                       # 空库时自动灌种子（225 条：44 属）
    print(f"[图鉴] 珊瑚图鉴数据库就绪：{CORAL_DB.stats()['total']} 条")
except Exception as _ce:                  # 图鉴挂了不影响识别主流程
    CORAL_DB = None
    print(f"[图鉴] 珊瑚图鉴数据库不可用：{type(_ce).__name__}: {_ce}")

# 拍摄条件阈值（若已标定则读取标定结果）
QUALITY_TH = DEFAULT_THRESHOLDS
_qp = ROOT / "reports" / "capture_quality_thresholds.json"
if _qp.exists():
    try:
        QUALITY_TH = json.loads(_qp.read_text(encoding="utf-8"))["thresholds"]
    except Exception:
        pass

# 珊瑚功能群（用于取出珊瑚区域给 Model B）
CORAL_GROUPS = {"alive", "bleached", "dead"}

DISCLAIMER = ("本结果由AI模型给出，仅供保育决策参考，不作为唯一依据。"
              "模型在拍摄深度 ≤10m、能见度良好时表现最佳；"
              "15m 以上浑浊水域需人工复核。本项目仅用于学术研究与竞赛，非商业用途。")

SEG = None
AGENT_RT = None   # 共享 Agent runtime（旧 /analyze 也走 Agent 编排，见 analyze 内说明）
SPECIES = None
BLEACH = None                   # 白化状态分类模型
# P16 附加：第二白化模型（纯域自适应版）—— 用于「共识弃权」：两模型一致才判定，
#     不一致则标记待人工复核。缺失时该功能安静降级（consensus=None）。
# P16 共识弃权的第二模型候选（按顺序找第一个可用的）。
# 为什么首选 multidomain2 而不是纯印太版：实测在**仙本那实拍**上，
#   纯印太版与线上 D4 分歧率高达 56.7%（它系统性偏向"死亡"），提示过密；
#   而 multidomain2（同为多域模型）分歧率仅 22.8%，且域内覆盖率 92–98%、
#   orig_test 宏 F1 0.9700（纯印太版为 0.9130）→ 把关更有意义。
# 可用环境变量覆盖：CONSENSUS_ALT=<权重目录名>（如 bleaching_all_koh_tao_bb 面向印太域）。
BLEACH_ALT_DIRS = ["bleaching_all_multidomain2", "bleaching_all_koh_tao_bb",
                   "bleaching_all_koh_tao"]
BLEACH_ALT = None               # 模块级初始化：/health 在 init 之前被调用也不能 NameError
# 共识弃权：主模型置信度低于此阈值且两模型分歧时，才提示「建议人工复核」；
# 否则只给「另一模型持不同意见」的弱提醒（避免一半以上上传都弹复核提示）
CONSENSUS_REVIEW_CONF = 0.90
# 第二模型置信度高于此值、且与主模型不一致 → 视为「强冲突」，同样提示人工复核
CONSENSUS_CONFLICT_CONF = 0.85
COUNTER = None                  # 珊瑚个体计数模型（P3，附加）
SEG_LOADED_DIR = None          # 实际加载的分割权重目录（供 /health 如实报告）
BLEACH_LOADED = None
# 模型后端：original=原交付权重；open-weights=开源替代权重（原 Release 404 时自动回退）
# 可用 CORAL_MODEL_BACKEND=original|open 显式指定；auto 时优先原权重，缺失则回退开源。
MODEL_BACKEND = "original"
DEVICE = torch.device("cuda" if torch.cuda.is_available() else "cpu")
app = FastAPI(title="蓝珊 · 珊瑚礁智能评估服务", version="2.0")


def _json_safe(obj):
    """递归清洗 NaN/Inf，避免 numpy/torch 计算中的非有限值导致 JSONResponse 500。

    某些图像（纯色/过暗/分割无珊瑚）在算覆盖率或置信度时会产生 0/0 → NaN，
    JSON 标准不允许 NaN，starlette 会抛 ValueError。这里统一转成 None（JSON null），
    前端按缺失值处理即可，不致整条响应失败。
    """
    import math
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    if isinstance(obj, dict):
        return {k: _json_safe(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_json_safe(v) for v in obj]
    # numpy 标量
    if hasattr(obj, "item") and not isinstance(obj, (str, bytes)):
        try:
            return _json_safe(obj.item())
        except Exception:
            return None
    return obj


# ---------------------------------------------------------------- 安全防护
# 这个服务会跑 4 个模型（吃 GPU），**一旦暴露到公网就等于把算力借给别人**。
# 本地/局域网演示无需任何配置；公开部署请至少设置 CORAL_API_TOKEN。
#   ① CORS：默认只放行本机与局域网来源（公网来源需显式用 CORAL_CORS_ORIGINS 指定）
#   ② Token：设置 CORAL_API_TOKEN 后，重接口需要 X-API-Token 或 ?token=
#   ③ 限流：每 IP 每分钟最多 CORAL_RATE_LIMIT 次重接口（默认 120）
_CORS_ENV = os.environ.get("CORAL_CORS_ORIGINS", "").strip()
if _CORS_ENV:
    _ALLOW_ORIGINS = [o.strip() for o in _CORS_ENV.split(",") if o.strip()]
else:
    _ALLOW_ORIGINS = []
_PRIVATE_ORIGIN_RE = (r"https?://(?:localhost|127\.0\.0\.1|\[::1\]|"
                      r"10(?:\.\d{1,3}){3}|192\.168(?:\.\d{1,3}){2}|"
                      r"172\.(?:1[6-9]|2\d|3[01])(?:\.\d{1,3}){2})(?::\d+)?")
app.add_middleware(CORSMiddleware,
                   allow_origins=_ALLOW_ORIGINS,
                   allow_origin_regex=(None if _ALLOW_ORIGINS else _PRIVATE_ORIGIN_RE),
                   allow_methods=["*"], allow_headers=["*"])

# 重接口（会真正跑模型）：建议公开部署时加 Token
# ⚠️ 不要把 "/corals" 放进来：它在 HEAVY_PATHS 里会让 `path in HEAVY_PATHS` 对 **GET /corals**
#    也成立 → 配了 Token 后图鉴列表接口直接 401，前端不带 Token 就整个图鉴打不开。
#    图鉴的写接口（POST/PUT/DELETE）已由下面的 is_catalog + method 判断覆盖。
HEAVY_PATHS = {"/analyze", "/analyze_base64", "/count", "/priority",
               "/corals/import", "/corals/seed"}
API_TOKEN = os.environ.get("CORAL_API_TOKEN", "").strip()
RATE_LIMIT = int(os.environ.get("CORAL_RATE_LIMIT", "60"))    # 每 IP 每分钟（默认收紧到 60）
_rate_hits = {}          # ip -> [时间戳]

# 会真正改数据的接口（未配 Token 时**只允许本机**调用，见 _access_guard）
MUTATING_PATHS = {"/corals/import", "/corals/seed"}


def _is_loopback(host):
    """127.0.0.1 / ::1 / localhost 视为本机。"""
    h = (host or "").strip()
    return h in ("127.0.0.1", "::1", "localhost", "::ffff:127.0.0.1")


@app.middleware("http")
async def _access_guard(request, call_next):
    """访问防护：Token 校验 + 每 IP 限流 + 写接口的本机限制。

    默认安全策略（不设任何环境变量时）：
    · 读接口（/health、/corals、/sample、网页资源）随便用 —— 演示不受影响；
    · 写接口（/corals/import、/corals/seed）**只允许本机**，防止同网段的其他人
      重置/改写图鉴库。要远程写，就设 CORAL_API_TOKEN 并带上 Token。
    · /analyze 等推理接口保持可用（手机演示要用），但限流默认 60 次/分钟/IP。

    ⚠️ OPTIONS 预检必须放行：浏览器对带自定义头（X-API-Token）的**跨域**请求会先发
    OPTIONS，而预检请求**不带自定义头** —— 若在这里按"无 Token"拒绝，浏览器就会直接把
    真实请求拦掉（表现为 TypeError: Failed to fetch）。跨域 + Token 的部署形态踩过这个坑。
    """
    # 预检放行，交给 CORSMiddleware 处理（预检本身不产生任何副作用）
    if request.method.upper() == "OPTIONS":
        return await call_next(request)
    path = request.url.path
    method = request.method.upper()
    client = (request.client.host if request.client else "?") or "?"
    is_catalog = path.startswith("/corals")
    guarded = (path in HEAVY_PATHS) or is_catalog
    if guarded:
        # 图鉴的读接口给页面用，不强制 Token；写接口（上传/改/删）在配了 Token 时必须带
        need_token = (path in HEAVY_PATHS) or (
            is_catalog and method in ("POST", "PUT", "DELETE", "PATCH"))
        if API_TOKEN and need_token:
            tok = request.headers.get("x-api-token") or request.query_params.get("token")
            if tok != API_TOKEN:
                return JSONResponse(
                    {"success": False, "detail": "需要 API Token：请求头 X-API-Token 或参数 ?token="},
                    status_code=401)
        # 未配置 Token 时：写接口只放行本机，避免同网段他人改写数据
        if not API_TOKEN and method in ("POST", "PUT", "DELETE", "PATCH") and \
                (path in MUTATING_PATHS or is_catalog) and not _is_loopback(client):
            return JSONResponse(
                {"success": False,
                 "detail": "未配置 CORAL_API_TOKEN 时，写接口仅允许本机调用（防止同网段他人改写数据）。"
                           "如需远程维护图鉴库：设置 CORAL_API_TOKEN 后带 X-API-Token 调用。"},
                status_code=403)
        if RATE_LIMIT > 0:
            ip = client
            now = time.time()
            hist = [t for t in _rate_hits.get(ip, []) if now - t < 60]
            if len(hist) >= RATE_LIMIT:
                return JSONResponse(
                    {"success": False, "detail": f"请求过于频繁（每 IP 每分钟上限 {RATE_LIMIT} 次）"},
                    status_code=429)
            hist.append(now)
            _rate_hits[ip] = hist
            if len(_rate_hits) > 2000:            # 简单清理，避免无限增长
                for k in [k for k, v in _rate_hits.items() if not v or now - v[-1] > 300]:
                    _rate_hits.pop(k, None)
    return await call_next(request)


def _load_counter():
    """加载珊瑚个体计数模型（P3 附加能力）。

    独立成函数是因为 load_models 的 open-weights 分支会提前 return，
    过去导致这段代码永远不执行、health 一直报 not_trained。
    """
    global COUNTER
    if COUNTER is not None:
        return
    if COUNT_CKPT.exists():
        try:
            from count_coral_yolo import CoralCounter
            COUNTER = CoralCounter(COUNT_CKPT)
            print("[加载] 个体计数模型: YOLOv9c（附加能力，不影响现有输出）")
        except Exception as e:
            COUNTER = None
            print(f"[跳过] 个体计数模型加载失败: {e}")
    else:
        print(f"[跳过] 个体计数模型未就绪（{COUNT_CKPT} 不存在，仅少一个附加字段）")


def load_models(prefer_degradinv=False):
    """加载模型。

    ⚠️ 默认使用**校准良好的原始 Coralscapes 权重**。
    退化不变性微调权重（segformer_coralscapes_degradinv）虽然把 15m 浑浊下的
    鲁棒性从 0% 恢复到 38%，但 L0 基准从 39.66% 漂移到 53.07%（+13.4 个百分点），
    **会破坏星地验证，不能用于绝对值输出**，仅在显式指定时加载。
    """
    global SEG, SPECIES, SEG_LOADED_DIR, BLEACH, BLEACH_ALT, BLEACH_LOADED, MODEL_BACKEND

    # ---- 模型后端选择：原权重缺失时自动回退到开源等价模型 ----
    # 原交付 weights/ 的 Release 已 404，本仓库不含权重；open_models 用同一 Coralscapes
    # SegFormer + 开源白化/属级模型补齐，且严格保持本文件所有输出字段语义不变。
    _backend = os.environ.get("CORAL_MODEL_BACKEND", "auto").strip().lower()
    _has_original_seg = (SEG_DIR / "config.json").exists()
    if _backend == "open" or (_backend == "auto" and not _has_original_seg):
        try:
            import open_models as OM
            MODEL_BACKEND = "open-weights"
            SEG = OM.load_open_segmenter(size=1024)
            SEG_LOADED_DIR = SEG_DIR          # 同款 Coralscapes 校准权重，segCalibrated 保持 true
            print("[加载] 分割模型: 开源 Coralscapes SegFormer-B2（与原项目同款）")
            SPECIES = OM.load_open_species()
            print(f"[加载] 属级模型: BioCLIP 零样本 34 属" if SPECIES else "[跳过] 属级模型已关闭")
            _mp, _ma = OM.load_open_bleach()
            BLEACH, BLEACH_LOADED = _mp, _mp["name"]
            print(f"[加载] 白化主模型: {_mp['name']}（类别={_mp['classes']}）")
            if _ma and os.environ.get("DISABLE_BLEACH_CONSENSUS", "").strip() not in ("1", "true", "yes"):
                BLEACH_ALT = _ma
                print(f"[加载] 白化共识模型: {_ma['name']}")
            else:
                BLEACH_ALT = None
            print(f"[后端] 开源权重已就绪：{OM.OPEN_ROOT}")
            _load_counter()
            return
        except Exception as e:
            print(f"[警告] 开源后端加载失败（{type(e).__name__}: {e}），尝试原有权重路径")
            if _backend == "open":
                raise
            MODEL_BACKEND = "original"

    d = SEG_DIR_INV if (prefer_degradinv and (SEG_DIR_INV / "config.json").exists()) else SEG_DIR
    SEG_LOADED_DIR = d
    print(f"[加载] 分割模型: {d.name}" + ("  ⚠️ 实验性权重（未校准）" if d == SEG_DIR_INV else "  （已校准）"))
    # 推理分辨率 1024（模型原生训练分辨率）。
    # 实测 Coralscapes 验证集 mIoU：512px=0.25 → 1024px=0.55（+120%），
    # 且星地验证在 1024px 下依然成立（38.05% vs 实地 39.56%）。耗时仅 378ms。
    SEG = CoralSegmenter(model_dir=d, size=1024)
    if SPECIES_CKPT.exists():
        try:
            import torchvision.transforms as T
            from torchvision import models
            import torch.nn as nn
            ck = torch.load(SPECIES_CKPT, map_location=DEVICE, weights_only=False)
            classes = ck["classes"]
            size = ck.get("img_size", 320)
            bb = ck["backbone"]
            if bb == "convnext_tiny":
                m = models.convnext_tiny(weights=None)
                m.classifier[2] = nn.Linear(m.classifier[2].in_features, len(classes))
            elif bb == "efficientnet_b0":
                m = models.efficientnet_b0(weights=None)
                m.classifier[1] = nn.Linear(m.classifier[1].in_features, len(classes))
            else:
                m = models.resnet50(weights=None)
                m.fc = nn.Linear(m.fc.in_features, len(classes))
            m.load_state_dict(ck["model"]); m.to(DEVICE).eval()
            SPECIES = {"model": m, "classes": classes, "size": size,
                       "tf": T.Compose([T.Resize(int(size * 1.14)), T.CenterCrop(size),
                                        T.ToTensor(),
                                        T.Normalize([0.485, 0.456, 0.406], [0.229, 0.224, 0.225])])}
            print(f"[加载] 属分类模型: {len(classes)} 类")
        except Exception as e:
            print(f"[跳过] 属分类模型加载失败: {e}")
    else:
        print("[跳过] 属分类模型未训练（仅输出覆盖率）")

    # ---- 白化状态分类模型 ----
    # 说明：BLEACH/BLEACH_LOADED/BLEACH_ALT 已在函数开头的 global 声明中覆盖

    def _load_bleach(name):
        """加载指定白化权重目录；失败返回 None（调用方决定是否降级）。"""
        w = ROOT / "weights" / name / "best.pt"
        if not w.exists():
            return None
        import torchvision.transforms as T
        from torchvision import models
        import torch.nn as nn
        ck = torch.load(w, map_location=DEVICE, weights_only=False)
        classes = ck["classes"]
        size = ck.get("img_size", 224)
        bb = ck["backbone"]
        if bb == "convnext_tiny":
            m = models.convnext_tiny(weights=None)
            m.classifier[2] = nn.Linear(m.classifier[2].in_features, len(classes))
        elif bb == "efficientnet_b0":
            m = models.efficientnet_b0(weights=None)
            m.classifier[1] = nn.Linear(m.classifier[1].in_features, len(classes))
        else:
            m = models.resnet50(weights=None)
            m.fc = nn.Linear(m.fc.in_features, len(classes))
        m.load_state_dict(ck["model"]); m.to(DEVICE).eval()
        mp = ROOT / "reports" / name / "metrics.json"
        Tt = (float(json.loads(mp.read_text(encoding="utf-8")).get("temperature", 1.0))
              if mp.exists() else 1.0)
        return {"model": m, "classes": classes, "size": size, "temp": Tt, "name": name,
                "tf": T.Compose([T.Resize(int(size * 1.14)), T.CenterCrop(size),
                                 T.ToTensor(),
                                 T.Normalize([0.485, 0.456, 0.406], [0.229, 0.224, 0.225])])}

    for name in BLEACH_DIRS:
        try:
            got = _load_bleach(name)
            if got is None:
                continue
            BLEACH, BLEACH_LOADED = got, name
            print(f"[加载] 白化分类模型: {name}  类别={got['classes']}  T={got['temp']:.4f}")
            break
        except Exception as e:
            print(f"[跳过] 白化模型 {name} 加载失败: {e}")
    if BLEACH is None:
        print("[跳过] 白化分类模型未就绪（白化评估将不可用）")

    # ---- P16 附加：第二白化模型（共识弃权；缺失即安静降级）----
    # 可用环境变量关闭：DISABLE_BLEACH_CONSENSUS=1 → 不加载第二模型（App 不再出现复核提示）。
    # 实测真实照片上两模型分歧率约 57%（第二模型在仙本那照片上系统性偏向"死亡"），
    # 若觉得提示过密可用此开关或打包时不带第二模型。
    BLEACH_ALT = None
    alt_dirs = BLEACH_ALT_DIRS
    _env_alt = os.environ.get("CONSENSUS_ALT", "").strip()
    if _env_alt:                      # 允许指定第二模型（如面向印太域时用 koh_tao_bb）
        alt_dirs = [_env_alt] + [d for d in BLEACH_ALT_DIRS if d != _env_alt]
        print(f"[共识] 已按 CONSENSUS_ALT 指定第二模型优先：{_env_alt}")
    if os.environ.get("DISABLE_BLEACH_CONSENSUS", "").strip() in ("1", "true", "yes"):
        print("[关闭] 共识弃权已通过 DISABLE_BLEACH_CONSENSUS 关闭 → consensus=null")
    else:
        for name in alt_dirs:
            if name == BLEACH_LOADED:
                continue
            try:
                got = _load_bleach(name)
                if got is None:
                    continue
                # 只有类别集合与主模型一致时才能做共识比较
                if BLEACH is not None and (sorted(map(str, got["classes"]))
                                           != sorted(map(str, BLEACH["classes"]))):
                    print(f"[跳过] 第二白化模型 {name} 类别与主模型不一致，无法做共识")
                    continue
                BLEACH_ALT = got
                print(f"[加载] 第二白化模型（共识弃权）: {name}  类别={got['classes']}")
                break
            except Exception as e:
                print(f"[跳过] 第二白化模型 {name} 加载失败: {e}")
    if BLEACH_ALT is None:
        print("[提示] 第二白化模型未就绪 → 共识弃权功能降级（consensus=null）")

    # ---- 珊瑚个体计数模型（P3 附加能力，只新增字段不改主结论）----
    _load_counter()


def count_coral_individuals(img: Image.Image, conf=None, iou=None):
    """P3 附加能力：珊瑚个体数量 + 位置。

    任何异常都返回 None（或带 error 的字典），**绝不影响**主结果可用性 ——
    计数是锦上添花，覆盖率/属/白化才是主结论。
    """
    if COUNTER is None:
        return None
    try:
        t0 = time.time()
        kw = {}
        if conf is not None:
            kw["conf"] = conf
        if iou is not None:
            kw["iou"] = iou
        r = COUNTER.count(img, **kw)
        r["elapsedMs"] = round((time.time() - t0) * 1000, 1)
        return r
    except Exception as e:
        return {"count": None, "error": f"{type(e).__name__}: {e}"}


CN_BC = {"bleached": "白化", "healthy": "健康", "dead": "死亡",
         "Bleached": "白化", "Healthy": "健康", "Dead": "死亡"}


def classify_bleaching(img: Image.Image, min_conf=0.55):
    """全图白化状态分类。

    ⚠️ 为什么不用分割模型的 bleachedPct：实测该指标在第三方白化数据集上
       AUC 仅 0.46（低于随机），跨域无效。白化状态必须由分类模型给出。

    P16 新增（**只增字段，不改既有键**）：若第二模型 `BLEACH_ALT` 可用，则额外给出
    `altLabel` / `consensus`。依据：实测「两模型一致才算判定、不一致交人工复核」在
    4 个测试集上都优于任一单模型（宏 F1 +0.02~0.07），代价是约 1/3~1/2 图片进入待复核
    （见 docs/项目交接与续接指引.md §9.16.13）。
    """
    if BLEACH is None:
        return None
    try:
        with torch.no_grad():
            x = BLEACH["tf"](img.convert("RGB")).unsqueeze(0).to(DEVICE)
            p = torch.softmax(BLEACH["model"](x).float() / BLEACH["temp"], 1)[0].cpu().numpy()
    except Exception:
        return None
    order = np.argsort(-p)
    top = [{"label": BLEACH["classes"][i], "labelCn": CN_BC.get(BLEACH["classes"][i], BLEACH["classes"][i]),
            "confidence": round(float(p[i]), 6)} for i in order]
    out = {
        "model": BLEACH["name"],
        "label": top[0]["label"], "labelCn": top[0]["labelCn"],
        "confidence": top[0]["confidence"],
        "reliable": top[0]["confidence"] >= min_conf,
        "probabilities": {BLEACH["classes"][i]: round(float(p[i]), 6) for i in range(len(BLEACH["classes"]))},
        "top": top[:3],
    }
    # ---- P16 附加：第二模型 + 共识（缺失时安静降级，不影响既有字段）----
    if BLEACH_ALT is not None:
        try:
            with torch.no_grad():
                xa = BLEACH_ALT["tf"](img.convert("RGB")).unsqueeze(0).to(DEVICE)
                pa = torch.softmax(BLEACH_ALT["model"](xa).float() / BLEACH_ALT["temp"], 1)[0].cpu().numpy()
            ia = int(pa.argmax())
            alt_label = BLEACH_ALT["classes"][ia]
            alt_cn = CN_BC.get(alt_label, alt_label)
            agree = (alt_label == top[0]["label"])
            # 三档提示：一致 / 强复核（主模型也不自信）/ 弱提醒（主模型高置信但有异议）。
            # 为什么需要分档：实测真实照片上两模型分歧率高达 56.7%，若分歧一律提示"建议人工复核"，
            # 会让一半以上的上传都出现复核提示（体验上像功能坏了）。分档后
            # 强复核只占 ~24%，其余降级为"另一模型持不同意见"的弱提醒，主结论仍然给出。
            if agree:
                severity = "agree"
            elif (top[0]["confidence"] < CONSENSUS_REVIEW_CONF
                  or float(pa[ia]) >= CONSENSUS_CONFLICT_CONF):
                # 强复核的两种情形：① 主模型自己不自信；② **两个模型都很自信却冲突**
                # （后者最危险：一定有一个模型大错，必须人工看）
                severity = "review"
            else:
                severity = "note"
            out["altModel"] = BLEACH_ALT["name"]
            out["altLabel"] = alt_label
            out["altLabelCn"] = alt_cn
            out["altConfidence"] = round(float(pa[ia]), 6)
            out["consensus"] = {
                "agree": bool(agree),
                "label": top[0]["label"] if agree else None,
                "labelCn": top[0]["labelCn"] if agree else None,
                "severity": severity,          # agree | review | note
                # review=True 表示应提示人工复核（两模型分歧 **且** 主模型置信度不足）
                "review": severity == "review",
                "reason": ("两模型判定一致，可直接采信" if agree
                           else (f"主模型判「{top[0]['labelCn']}」但置信度仅 "
                                 f"{top[0]['confidence']:.0%}，第二模型判「{alt_cn}」，建议人工复核"
                                 if severity == "review" else
                                 f"主模型判「{top[0]['labelCn']}」（置信度 {top[0]['confidence']:.0%}），"
                                 f"第二模型持不同意见（「{alt_cn}」），仅供参考")),
            }
        except Exception:
            out["consensus"] = None
    else:
        out["consensus"] = None
    return out


def classify_coral_region(img: Image.Image, pred: np.ndarray, topk=3, min_conf=0.40):
    """从分割掩膜取出珊瑚像素 → 裁剪外接框 → 属分类。

    返回 None 的情况：
      · 属分类模型未加载
      · 珊瑚像素占比过低（<2%）
      · **最高置信度低于 min_conf**（如模型尚在训练中）——此时不给结论，
        避免把欠训练的预测当成识别结果输出
    """
    if SPECIES is None:
        return None
    h, w = pred.shape
    # 把 pred 映射回原图尺寸
    names = np.array([SEG.id2label.get(int(c), f"class_{c}") for c in range(SEG.n_classes)])
    grp = np.array([functional_group(n) for n in names])
    coral_mask = np.isin(grp[pred], list(CORAL_GROUPS))
    if coral_mask.sum() < (h * w) * 0.02:
        return None
    ys, xs = np.where(coral_mask)
    y0, y1, x0, x1 = ys.min(), ys.max(), xs.min(), xs.max()
    Ih, Iw = img.size[1], img.size[0]
    sy, sx = Ih / h, Iw / w
    box = (int(x0 * sx), int(y0 * sy), int(x1 * sx) + 1, int(y1 * sy) + 1)
    crop = img.convert("RGB").crop(box)
    if crop.size[0] < 16 or crop.size[1] < 16:
        return None
    with torch.no_grad():
        x = SPECIES["tf"](crop).unsqueeze(0).to(DEVICE)
        p = torch.softmax(SPECIES["model"](x).float(), 1)[0]
        conf, idx = p.topk(min(topk, len(SPECIES["classes"])))
    top1_conf = float(conf[0])
    if top1_conf < min_conf:
        return {"regionBox": box, "coralPixelRatio": round(float(coral_mask.mean()), 4),
                "top": [], "reliable": False,
                "note": f"最高置信度 {top1_conf:.1%} 低于门槛 {min_conf:.0%}，本次不给出属级结论"}
    return {
        "regionBox": box,
        "coralPixelRatio": round(float(coral_mask.mean()), 4),
        "reliable": True,
        "top": [{"genus": SPECIES["classes"][i], "confidence": round(float(c), 6)}
                for c, i in zip(conf, idx)],
    }


@app.get("/health")
def health():
    return {"status": "ok", "device": str(DEVICE),
            "modelBackend": MODEL_BACKEND,
            "segmentation": "loaded" if SEG else "missing",
            "species": "loaded" if SPECIES else "not_trained",
            "segModel": SEG_LOADED_DIR.name if SEG_LOADED_DIR else "none",
            "segCalibrated": SEG_LOADED_DIR == SEG_DIR,
            "categories": SEG.n_classes if SEG else 0,
            # P3 新增：个体计数模型状态（原有字段语义与取值均未改动）
            "coralCounter": "loaded" if COUNTER else "not_trained",
            # P16 新增：第二白化模型（共识弃权用）；既有字段不受影响
            "bleachAlt": (BLEACH_ALT["name"] if BLEACH_ALT else "not_loaded"),
            # 珊瑚图鉴数据库（SQLite）：收录条目数；不可用时为 -1
            "coralCatalog": (CORAL_DB.stats()["total"] if CORAL_DB else -1),
            # 编排中枢状态（置信度路由 + VLM 判读后端）
            "orchestration": orch_status()}


@app.get("/sample")
def sample(index: int = 0, cat: str = "CORAL", set: str = None):
    """返回一张真实 NOAA 数据集 patch，供端到端自测使用（非演示样例）。

    小程序的 wx.chooseMedia 需要人工选择文件，无法自动化；
    此接口让开发者用 wx.downloadFile 取到真实图片路径，从而跑通完整链路。
    图像来自 NOAA PIFSC ESD 公开白化数据集的 test 划分，是真实标注数据。

    set: CORAL（健康）| CORAL_BL（白化）
    """
    # 兼容旧参数名 set=（本轮之前的前端调用），内部统一用 cat，避免遮蔽内置 set()
    key = (set or cat or "CORAL").upper()
    base = ROOT.parent / "DATA" / "noaa_bleaching" / "test"
    dirs = {"CORAL": base / "CORAL", "CORAL_BL": base / "CORAL_BL"}
    d = dirs.get(key)
    if d is None:
        raise HTTPException(400, f"未知分类 {key}，可选 {list(dirs)}")
    if not d.exists():
        raise HTTPException(404, f"数据目录不存在: {key}")
    # 用 dict.fromkeys 去重（Windows 大小写不敏感，*.PNG 与 *.png 会命中同一批文件）
    files = list(dict.fromkeys(list(d.glob("*.PNG")) + list(d.glob("*.png"))))
    files.sort()
    if not files:
        raise HTTPException(404, "无可用图像")
    f = files[index % len(files)]
    return FileResponse(str(f), media_type="image/png",
                        headers={"X-Sample-Name": f.name, "X-Sample-Count": str(len(files)),
                                 "X-Sample-Set": key})


@app.get("/sample/list")
def sample_list(limit: int = 20):
    base = ROOT.parent / "DATA" / "noaa_bleaching" / "test"
    dirs = {"CORAL": base / "CORAL", "CORAL_BL": base / "CORAL_BL"}
    out = {}
    for k, d in dirs.items():
        # 去重 + 排序（Windows 大小写不敏感，*.PNG 与 *.png 命中同一批文件，必须去重）
        fs = list(dict.fromkeys(list(d.glob("*.PNG")) + list(d.glob("*.png")))) if d.exists() else []
        fs.sort()
        out[k] = {"count": len(fs), "first": [f.name for f in fs[:limit]]}
    return out


def _tier_lite_agent(out: dict) -> dict:
    """公众版 agent 块：只保留轻量化科普结论，隐藏深度研判数据。
    专业版（tier=pro）才有：决策 trace、DHW 数字序列、优先级得分明细、
    中英报告文件、复核/反思记录 —— 与说明书的分层用户契约一致。"""
    res = out.get("result") or {}
    sp = (res.get("species") or {})
    t1 = sp.get("top1") or {}
    th = res.get("thermal") or {}
    fc = th.get("forecast") or {}
    pr = res.get("priority") or {}
    health_comp = res.get("healthComposition") or {}
    bg = res.get("bleachGrade") or {}
    conf = t1.get("displayConfidence")
    margin = t1.get("margin")
    certainty = (sp.get("certainty") or "")
    # 置信描述以「判别是否分明」为主：先看 certainty/margin，再看 top5 占比。
    # 避免 180 类 softmax 摊薄绝对概率后一律显示"较低"。
    if certainty == "high" or (margin is not None and margin >= 0.35):
        conf_txt = "较高"
    elif certainty == "medium" or (margin is not None and margin >= 0.18) or (conf or 0) >= 0.38:
        conf_txt = "中等"
    else:
        conf_txt = "一般，建议复核"

    # —— 气候韧性评分：把热压力/白化/修复紧迫/历史白化折算成 0-100 韧性分，
    #    让 APP 上的「气候韧性」有可复核的数字，而不是一句口号。 ——
    def _f(v):
        try:
            return float(v or 0)
        except (TypeError, ValueError):
            return 0.0

    dhw = _f(fc.get("dhwMax"))
    grade = _f(res.get("bleachGrade") or 1)
    pscore = _f(pr.get("score"))
    hist = fc.get("history") or {}
    series = hist.get("series") or []
    alert_n = sum(1 for r in series if _f((r or {}).get("dhwMax")) >= 4)
    heat_cost = min(1.0, dhw / 8.0) * 40
    bleach_cost = min(1.0, grade / 4.0) * 25
    urgency_cost = min(1.0, pscore / 100.0) * 20
    history_cost = (alert_n / len(series) * 15) if series else 7.5
    resilience_score = int(round(max(0, min(100,
        100 - heat_cost - bleach_cost - urgency_cost - history_cost))))
    resilience_label = "高" if resilience_score >= 70 else "中" if resilience_score >= 45 else "低"
    resilience = {
        "score": resilience_score, "label": resilience_label,
        "drivers": {
            "heat": round(heat_cost, 1), "bleach": round(bleach_cost, 1),
            "urgency": round(urgency_cost, 1), "history": round(history_cost, 1)
        },
        "note": "按热压力/白化/修复紧迫/历史白化四项扣减；分值越高代表礁区抵御热浪并恢复的能力越强"
    }

    # 低风险点位原管线不给 actions；这里兜底生成可执行的保育建议
    pri_full = dict(pr)
    if not (pri_full.get("actions") or []):
        if dhw >= 8:
            pri_full["actions"] = [f"DHW 达 {dhw:.2f}，处于严重热应激；暂停苗种投放，启动应急监测与白化复核"]
        elif dhw >= 4:
            pri_full["actions"] = [f"DHW {dhw:.2f} 已达白化警戒；暂缓投放，优先排查热压力来源并加强巡护"]
        else:
            pri_full["actions"] = [f"DHW {dhw:.2f} 热压力平稳；可维持季度监测，优先保护现有活珊瑚覆盖"]

    # 种级研判：top-3 候选 + 领先幅度，供"珊瑚种类研判"卡（与属卡同一口径）
    top_list = (sp.get("top5") or [])[:3]
    sp_top3 = [{"nameCn": s.get("nameCn") or "", "scientificName": s.get("scientificName") or "",
                "confidence": s.get("displayConfidence") if s.get("displayConfidence") is not None else s.get("confidence")}
               for s in top_list]

    advice = ("该片珊瑚状况良好，可继续保持定期观察"
              if (pr.get("label") == "低") else
              "建议关注该片珊瑚健康变化，必要时联系保育机构复核")
    return {
        "tier": "public",
        "speciesLite": {
            "nameCn": t1.get("nameCn"), "scientificName": t1.get("scientificName"),
            "genus": t1.get("genus"),
            "confidenceText": conf_txt,
            "confidencePct": round((conf or 0) * 100, 1),
            "top3": sp_top3,
            "reliable": bool(t1.get("margin") and t1.get("margin") >= 0.35),
            "note": (sp.get("note") or "") if isinstance(sp, dict) else "",
            "blurb": f"AI 初步判断这是{t1.get('nameCn') or '珊瑚'}（{t1.get('scientificName') or ''}），"
                     f"判断把握{conf_txt}。",
        },
        "climateLite": {
            "level": fc.get("level"),
            "summary": fc.get("anomalyNote") or "",
        },
        "priorityLite": {"level": pr.get("level") or pr.get("label")},
        # 默认把第一版就有的深度研判数据还给公众版（前端负责友好呈现）
        "thermal": {"forecast": fc, "live": bool(th.get("live"))},
        "priority": pri_full,
        "resilience": resilience,
        # 白化五级 + 多源融合健康构成（活/部分白化/完全白化/死亡，自洽=100%）
        "bleachGrade": bg,
        "healthComposition": health_comp,
        "advice": advice,
        "note": "公众版即展示可复核的气候韧性 / 修复优先级数字；完整决策留痕与中英报告请使用专业版",
    }


@app.post("/analyze")
async def analyze(request: Request, file: UploadFile = File(...),
                  enhance_first: bool = False,
                  lat: float = Form(None), lon: float = Form(None),
                  year: int = Form(None), count: bool = True,
                  tier: str = Form(None)):
    # 兼容两种传参方式：
    #   · 表单字段（小程序 wx.uploadFile 的 formData 走这条）
    #   · 查询参数（curl / Skill 拼接 URL 走这条）
    if lat is None or lon is None:
        qp = request.query_params
        lat = lat if lat is not None else (float(qp["lat"]) if "lat" in qp else None)
        lon = lon if lon is not None else (float(qp["lon"]) if "lon" in qp else None)
        if year is None and "year" in qp:
            year = int(qp["year"])
    # 分层用户：pro=专业版（全量深度研判），public=公众版（轻量化科普结论）。
    # 查询参数也接受 tier，方便网页端/技能调用。
    if not tier:
        tier = request.query_params.get("tier", "public").strip().lower() or "public"
    tier = "pro" if str(tier).lower() in ("pro", "professional", "premium", "trial") else "public"
    if SEG is None:
        raise HTTPException(503, "分割模型未加载")
    data = await file.read()
    if not data:
        raise HTTPException(400, "空文件")
    try:
        img = Image.open(io.BytesIO(data))
    except Exception:
        raise HTTPException(400, "无法解析图片")

    # —— Agent 编排优先（蓝珊 APP 接入 Agent 的关键）：一次推理同时产出
    #    原有字段（cover/bleaching/coralRegion/climate/restoration…）+ agent 扩展块
    #    （种级 top-1 / DHW / 优先级 / 中英报告 / trace）。编排失败自动回落旧管线。 ——
    if AGENT_RT is not None:
        try:
            req = {"kind": "image", "imageBytes": data, "lat": lat, "lon": lon,
                   "year": year, "pointId": "unbound", "question": "",
                   "report": True, "source": "app_upload"}
            # 同步重推理放线程池执行：不阻塞 event loop，health/页面请求可并发响应
            # （此前 e2e 期间 health 卡死、前端 45s 超时的根因之一就在这里）
            from starlette.concurrency import run_in_threadpool

            def _run_agent():
                with _INFER_LOCK:
                    return AGENT_RT.run(req)

            out = await run_in_threadpool(_run_agent)
            body = dict(out.get("appPayload") or {})
            if tier == "pro":
                body["agent"] = {
                    "tier": "pro",
                    "taskId": out.get("taskId"), "analysisId": out.get("analysisId"),
                    "summary": out.get("summary"), "trace": out.get("trace"),
                    "reflection": out.get("reflection"), "review": out.get("review"),
                    "species": (out.get("result") or {}).get("species"),
                    "thermal": (out.get("result") or {}).get("thermal"),
                    "bleachGrade": (out.get("result") or {}).get("bleachGrade"),
                    "healthComposition": (out.get("result") or {}).get("healthComposition"),
                    "cots": (out.get("result") or {}).get("cots"),
                    "enhancement": (out.get("result") or {}).get("enhancement"),
                    "priority": (out.get("result") or {}).get("priority"),
                    "citations": (out.get("result") or {}).get("citations"),
                    "report": (out.get("result") or {}).get("report"),
                    "pointBinding": out.get("pointBinding"),
                    "plan": out.get("plan"),
                }
            else:
                # 公众版：保留气候韧性与修复优先级研判（第一版既有能力，默认可见）
                body["agent"] = _tier_lite_agent(out)
            body["userTier"] = tier
            body["inferenceMs"] = out.get("totalMs")
            return JSONResponse(_json_safe(body))
        except Exception as e:
            print(f"[Agent] /analyze 编排失败，回落旧管线：{type(e).__name__}: {e}")

    t0 = time.time()
    # ① 先做拍摄条件自检：超出适用边界时明确告知，而不是编一个覆盖率数字
    qm = quality_metrics(img)
    qv = quality_verdict(qm, QUALITY_TH)

    src = enhance(img, clahe=True) if enhance_first else img
    pred, cls_frac, grp = SEG.segment(src)

    # ② 白化状态：由**分类模型**给出（分割模型的白化像素占比经实测跨域无效）
    bleach = classify_bleaching(img)

    cover = {GROUP_CN.get(g, g): round(v, 6) for g, v in sorted(grp.items(), key=lambda kv: -kv[1])}
    coral_total = grp.get("alive", 0) + grp.get("bleached", 0) + grp.get("dead", 0)
    live = grp.get("alive", 0.0)
    bleach_ratio = (grp.get("bleached", 0.0) / coral_total) if coral_total > 0 else 0.0

    result = {
        "success": True,
        "cover": {
            "alivePct": round(live, 6),
            "bleachedPct": round(grp.get("bleached", 0.0), 6),
            "deadPct": round(grp.get("dead", 0.0), 6),
            "algaePct": round(grp.get("algae", 0.0), 6),
            "substratePct": round(grp.get("substrate", 0.0), 6),
            "seagrassPct": round(grp.get("seagrass", 0.0), 6),
            "coralTotalPct": round(coral_total, 6),
            "bleachingShareOfCoral": round(bleach_ratio, 6),
        },
        "groups": cover,
        "topClasses": [{"name": k, "pct": round(v, 6)}
                       for k, v in sorted(cls_frac.items(), key=lambda kv: -kv[1])[:8]],
        "coralRegion": classify_coral_region(img, pred),
        "bleaching": bleach,
        # P3 新增字段（附加能力）：珊瑚个体数量 + 位置。count=False 时为 None。
        # 注意：只新增键，上面所有既有键的名称、类型与取值口径均未改动。
        "coralCount": count_coral_individuals(src) if count else None,
        "captureQuality": {
            "level": qv["level"],            # good / warn / poor
            "usable": qv["usable"],
            "contrast": qm["contrast"],
            "rgRatio": qm["rgRatio"],
            "message": qv["message"],
            # 阈值由服务端下发，避免前端硬编码过期
            "thresholds": {
                "goodContrast": QUALITY_TH["good"]["contrast"],
                "warnContrast": QUALITY_TH["warn"]["contrast"],
            },
        },
        "enhanced": bool(enhance_first),
        "disclaimer": DISCLAIMER,
        "inferenceMs": round((time.time() - t0) * 1000, 1),
    }

    # ③ 综合研判（可选）：给出坐标时，融合图像 + NOAA 环境数据，输出修复优先级
    if lat is not None and lon is not None:
        try:
            result["climate"] = climate_anywhere(lat, lon, year)
            # 新增（P5 之外的独立能力）：往年白化预警记录 → 投放时间窗建议
            result["deployment"] = climate_profile_for(lat, lon)
            result["restoration"] = assess_restoration(
                cover={
                    "alivePct": live,
                    "bleachedPct": grp.get("bleached", 0.0),
                    "deadPct": grp.get("dead", 0.0),
                    "algaePct": grp.get("algae", 0.0),
                    "substratePct": grp.get("substrate", 0.0),
                    "coralTotalPct": coral_total,
                },
                climate=result["climate"],
                coral_region=result["coralRegion"],
                capture_quality=result["captureQuality"],
                cell=result["climate"],
                # 把已算好的档案传进去（并把坐标也带上），否则研判拿不到历史热压力，
                # 投放建议会退化成"未提供经纬度"（本会话实测踩过）
                profile=result["deployment"],
                lat=lat, lon=lon, year=year,
            )
        except Exception as e:      # 研判失败不影响主结果
            # 保证响应形状一致：任一环节失败也要有这几个键（否则前端可能 KeyError）
            result.setdefault("climate", None)
            result.setdefault("deployment", None)
            result["restoration"] = None
            result["climateError"] = f"{type(e).__name__}: {e}"
    else:
        result["climate"] = None
        result["deployment"] = None
        result["restoration"] = None
        result["restorationHint"] = "传入 lat/lon 即可获得气候背景与修复优先级研判"

    # ③b 国标研判（GB/T 45025-2024）：无论有无坐标都给出，让上传图片即可看到
    #     完整国标流程 + 逐指标评估 + 气候韧性 + 修复优先级。气候维度随坐标有无自动可用/降级。
    try:
        from gb_assessment import assess_gb as _assess_gb
        gb_cover = {
            "alivePct": live,
            "bleachedPct": grp.get("bleached", 0.0),
            "deadPct": grp.get("dead", 0.0),
            "algaePct": grp.get("algae", 0.0),
            "coralTotalPct": coral_total,
        }
        result["gbAssessment"] = _assess_gb(
            cover=gb_cover,
            bleaching=result.get("bleaching"),
            coral_region=result.get("coralRegion"),
            climate=result.get("climate"),
        )
    except Exception as e:   # 国标研判失败不影响主识别结果
        result["gbAssessment"] = None
        result["gbError"] = f"{type(e).__name__}: {e}"

    return JSONResponse(_json_safe(result))


@app.post("/analyze_v2")
async def analyze_v2(request: Request, file: UploadFile = File(...),
                     enhance_first: bool = False,
                     lat: float = Form(None), lon: float = Form(None),
                     year: int = Form(None), count: bool = True,
                     orchestrate: bool = Form(True)):
    """v2 编排版：在 /analyze 全部诊断结果之上，叠加置信度驱动的路由决策。

    - 完全兼容 /analyze 的所有入参与输出字段（在其基础上只增 orchestration 相关）。
    - orchestrate=false 可关闭编排，行为等同 /analyze。
    - 分歧样本会经 VLM 二次判读（若配置了后端），并给出可追溯的 trace。
    """
    # 复用 /analyze 得到完整诊断结果，避免重复维护两套推理逻辑
    base_resp = await analyze(request, file, enhance_first, lat, lon, year, count)
    result = json.loads(base_resp.body)
    if not orchestrate or ORCHESTRATOR is None:
        result["orchestration"] = {"enabled": False}
        return JSONResponse(result)

    # 重新读一次文件用于 VLM 判读（UploadFile 已被 analyze 消费，需 seek 回起点）
    img_for_vlm = None
    if os.environ.get("ORCH_VLM_BACKEND", "rule") in ("http", "function"):
        try:
            await file.seek(0)
            img_for_vlm = Image.open(io.BytesIO(await file.read())).convert("RGB")
        except Exception:
            img_for_vlm = None

    qg = None
    cq = result.get("captureQuality") or {}
    if cq.get("usable") is False:
        qg = {"pass": False, "reason": cq.get("message", "拍摄质量不达标"),
              "grade": cq.get("level")}

    orch = ORCHESTRATOR.orchestrate(result, img=img_for_vlm, quality_gate=qg)
    result["bleaching"] = orch.final_bleaching or result.get("bleaching")
    if orch.final_genus:
        result["coralRegion"] = orch.final_genus
    result["needReview"] = orch.need_review
    result["route"] = orch.route
    result["orchestration"] = orch.to_dict()["orchestration"]
    result["orchestration"]["enabled"] = True
    return JSONResponse(result)


# ---------------------------------------------------------------- 国标研判（GB/T 45025-2024）
@app.post("/assess/gb")
def assess_gb_endpoint(payload: dict):
    """国标研判：把 AI 识别结果整理为 GB/T 45025-2024 评估指标 + 三级评估框架。

    body: {cover, bleaching?, coralRegion?, climate?, target?, baseline?}
    AI 只代替人眼读图；站位/多时相调查/病害/补充量等专业步骤仍需人工按标准执行。
    """
    try:
        from gb_assessment import assess_gb as _assess
        r = _assess(
            cover=payload.get("cover") or {},
            bleaching=payload.get("bleaching"),
            coral_region=payload.get("coralRegion"),
            climate=payload.get("climate"),
            target=payload.get("target"),
            baseline=payload.get("baseline"),
        )
        return JSONResponse(r)
    except Exception as e:
        raise HTTPException(500, f"国标研判失败: {type(e).__name__}: {e}")


@app.get("/assess/indicators")
def gb_indicators():
    """国标基本指标中英对照表（含 AI 可读性标注）。"""
    try:
        from gb_assessment import indicators_bilingual
        return JSONResponse({"standard": "GB/T 45025-2024", "indicators": indicators_bilingual()})
    except Exception as e:
        raise HTTPException(500, str(e))


# ---------------------------------------------------------------- 中英文报告下载
@app.post("/report/download")
def report_download(payload: dict):
    """生成中英文报告，返回可下载的 HTML/PDF 文件路径（相对静态目录）。

    body: {priorityResult: {...}, siteName?: str}
    priorityResult 为 /priority 或 /assess/gb 的返回结果。
    产物写到 web/reports/，前端用 <a download> 或 curl 直接下载。
    """
    try:
        from report_export import export_report, build_report_from_analysis
        pr = payload.get("priorityResult") or {}
        # 没填坐标时不会有 restoration.report：用识别结果 + 国标研判兜底组装，
        # 保证"上传照片即可下载中英文报告"这个能力始终可用。
        if not (isinstance(pr, dict) and pr.get("report")):
            analysis = payload.get("analysis") or payload.get("result") or {}
            if isinstance(analysis, dict) and analysis:
                pr = build_report_from_analysis(analysis)
            elif isinstance(pr, dict):
                pr.setdefault("report", "")
        site = payload.get("siteName") or "珊瑚礁评估"
        analysis = payload.get("analysis") or payload.get("result") or {}
        if not isinstance(analysis, dict):
            analysis = {}
        out_dir = ROOT / "web" / "reports"
        paths = export_report(pr, out_dir, site_name=site, analysis=analysis or None)
        # 转成前端可访问的 URL（相对路径），并标注文件是否存在
        urls = {}
        for k, p in paths.items():
            if not p:
                urls[k] = None
            else:
                urls[k] = {"url": "/reports/" + Path(p).name, "file": Path(p).name}
        return JSONResponse({"ok": True, "generatedAt": time.strftime("%Y-%m-%d %H:%M:%S"),
                             "files": urls,
                             "pdfAvailable": any(paths.get(k) for k in ("pdf_zh", "pdf_en"))})
    except Exception as e:
        raise HTTPException(500, f"报告生成失败: {type(e).__name__}: {e}")


@app.post("/analyze_base64")
async def analyze_base64(request: Request, payload: dict):
    """base64 传图的 /analyze 等价入口（JSON body）。

    body 字段与 /analyze 同口径，全部可选：
      {"image_base64": "...", "enhance_first": false,
       "lat": 4.4, "lon": 118.8, "year": 2024, "count": true}
    不给 lat/lon 时与 /analyze 一致：climate/deployment/restoration 为 null。
    """
    b64 = payload.get("image_base64") or ""
    if "," in b64[:100]:                      # 容忍 data:image/jpeg;base64, 前缀
        b64 = b64.split(",", 1)[1]
    try:
        img = Image.open(io.BytesIO(base64.b64decode(b64)))
    except Exception:
        raise HTTPException(400, "base64 解码失败")
    buf = io.BytesIO()
    img.convert("RGB").save(buf, format="JPEG", quality=92)
    buf.seek(0)

    class _F:                                 # 最小 UploadFile 替身（analyze 只用 await read()）
        filename = "base64.jpg"

        async def read(self):
            return buf.getvalue()

    def _opt_float(v):
        if v is None or v == "":
            return None
        try:
            return float(v)
        except (TypeError, ValueError):
            raise HTTPException(400, f"lat/lon 必须是数字，收到 {v!r}")

    def _opt_int(v):
        if v is None or v == "":
            return None
        try:
            return int(v)
        except (TypeError, ValueError):
            raise HTTPException(400, f"year 必须是整数，收到 {v!r}")

    # enhance_first 优先取 body 字段，其次退回查询参数（与 /analyze?enhance_first= 一致）
    ef = payload.get("enhance_first")
    if ef is None:
        ef = request.query_params.get("enhance_first", "").strip().lower() in ("1", "true", "yes")
    cnt = payload.get("count", True)

    # ⚠️ 必须关键字传参：analyze 的形参顺序是
    #    (request, file, enhance_first, lat, lon, year, count)，
    #    位置传参会把 enhance_first 塞进 file 槽 → `file.read()` 抛
    #    AttributeError: 'bool' object has no attribute 'read' → 网页拿 500。
    return await analyze(request,
                         file=_F(),
                         enhance_first=bool(ef),
                         lat=_opt_float(payload.get("lat")),
                         lon=_opt_float(payload.get("lon")),
                         year=_opt_int(payload.get("year")),
                         count=(True if cnt is None else bool(cnt)))


# ---------------------------------------------------------------- Agent 研判
@app.post("/agent/analyze")
async def agent_analyze(request: Request, payload: dict):
    """Agent 式研判：base64 图片 → 先识别 → 再由 CoralAgent 自主调度工具完成研判。

    body: {"image_base64": "...", "question": "识别白化并按国标评估修复优先级",
           "lat": ..., "lon": ..., "year": ...}
    返回: {agent, question, answer, result, trace, toolsUsed, analysis}
      · answer   —— Agent 自然语言结论
      · trace    —— ReAct 执行轨迹（thought/action/observation）
      · analysis —— 原始识别结果（与 /analyze 同口径）
    """
    question = payload.get("question") or "识别白化、珊瑚种类并按国标评估修复优先级和气候韧性"
    b64 = payload.get("image_base64") or ""
    if not b64:
        raise HTTPException(400, "缺少 image_base64")
    # 复用 analyze_base64 的识别链路：构造一个等价请求对象
    # 直接调用 analyze_base64 会返回 JSONResponse，需要解析出 dict
    inner = await analyze_base64(request, payload)
    import json as _json
    try:
        analysis = _json.loads(inner.body)
    except Exception:
        analysis = {}

    # 把识别结果整理成 Agent 工作记忆
    state = {
        "question": question,
        "cover": analysis.get("cover") or {},
        "bleaching": analysis.get("bleaching") or {},
        "coralRegion": analysis.get("coralRegion") or {},
        "captureQuality": analysis.get("captureQuality"),
        "climate": analysis.get("climate"),
    }
    try:
        from coral_agent import CoralAgent
        agent = CoralAgent()
        result = agent.run(state)
    except Exception as e:
        raise HTTPException(500, f"Agent 调度失败: {type(e).__name__}: {e}")
    result["analysis"] = analysis
    return JSONResponse(_json_safe(result))


@app.get("/agent/tools")
def agent_tools():
    """列出 Agent 可调用的 Skill 工具清单。"""
    from coral_agent import default_tools
    return JSONResponse({"agent": "CoralAgent/ReAct",
                         "tools": [{"name": t.name, "description": t.description,
                                    "requires": t.requires, "intents": t.intents}
                                   for t in default_tools()]})


# ---------------------------------------------------------------- 个体计数（P3）
@app.post("/count")
async def count_only(file: UploadFile = File(...),
                     conf: float = Form(0.20), iou: float = Form(0.5),
                     enhance_first: bool = False):
    """P3 附加端点：只做珊瑚个体计数（YOLOv9c），不跑分割/分类。

    返回：个体总数 + 每个个体的像素框与置信度。
    `/analyze` 的响应里也新增了同样口径的 `coralCount` 字段（附加，不覆盖既有结论）。
    """
    if COUNTER is None:
        raise HTTPException(503, "个体计数模型未加载（缺少 weights/yolo_coral/best.pt）")
    data = await file.read()
    if not data:
        raise HTTPException(400, "空文件")
    try:
        img = Image.open(io.BytesIO(data))
    except Exception:
        raise HTTPException(400, "无法解析图片")
    src = enhance(img, clahe=True) if enhance_first else img
    r = count_coral_individuals(src, conf=conf, iou=iou) or {}
    r["enhanced"] = bool(enhance_first)
    r["disclaimer"] = DISCLAIMER
    return JSONResponse(r)


# ---------------------------------------------------------------- 环境数据
@app.get("/climate")
def climate(lat: float, lon: float, year: int = None):
    """环境数据插件：查询某坐标的海表热压力（NOAA CRW DHW / 白化预警等级）。"""
    return JSONResponse(climate_anywhere(lat, lon, year))


@app.get("/climate/profile")
def climate_profile(lat: float, lon: float):
    """投放窗口与热压力档案：把**往年白化预警记录**（DHW/BAA/HotSpot，2023–2025）变成
    「建议避开哪几个月投放 / 哪些格点在热压力维度上更友好」的规则化建议。

    ⚠️ 三条口径（响应里也带）：仅热压力维度、样本仅 3 年、5km 格点非礁点；
    且**不是投放效果评估**（项目没有投放后的存活率数据）。
    与 `/climate` 相同的**空间覆盖闸门**：网格外返回 `ok=false`。
    """
    return JSONResponse(climate_profile_for(lat, lon))


@app.get("/climate/cells")
def climate_cells(limit: int = 200):
    """列出可用格点（供前端做点位选择）。"""
    import climate_context as cc
    rows = cc.cell_table()[:max(1, min(limit, 2000))]
    return JSONResponse({
        "count": len(rows),
        "cells": [{"year": y, "lat": la, "lon": lo, "dhwMax": m,
                   "baaLabel": b, "daysDhwGe8": g} for y, la, lo, m, b, g in rows],
    })


# ---------------------------------------------------------------- 综合研判
@app.post("/priority")
def priority(payload: dict):
    """
    综合研判插件：融合图像结果 + 环境数据，输出修复优先级与保育报告。

    body:
      {
        "cover": {alivePct, bleachedPct, deadPct, algaePct, coralTotalPct},
        "lat": 4.4, "lon": 118.8, "year": 2024,          # 可选，给了就查气候
        "coralRegion": {...}, "captureQuality": {...}     # 可选
      }
    """
    cover = payload.get("cover") or {}
    lat, lon, year = payload.get("lat"), payload.get("lon"), payload.get("year")
    climate = None
    if lat is not None and lon is not None:
        climate = climate_anywhere(lat, lon, year)
    r = assess_restoration(
        cover=cover, climate=climate,
        coral_region=payload.get("coralRegion") or {},
        capture_quality=payload.get("captureQuality") or {},
        cell=climate,
        # ⚠️ 必须把坐标传下去：否则研判拿不到「往年热压力档案」，
        #    投放建议会退化成"未提供经纬度"（/analyze 与 /priority 都踩过）
        lat=lat, lon=lon, year=year,
    )
    return JSONResponse(r)


# ---------------------------------------------------------------- 珊瑚图鉴数据库
# 页面读：GET /corals（搜索/属筛选/分页）· GET /corals/stats
# 后台写：POST /corals · POST /corals/import（上传 JSON/CSV/TSV）
#         PUT /corals/{id} · DELETE /corals/{id} · POST /corals/seed（种子补录）
# 后台页面：/admin.html 。配了 CORAL_API_TOKEN 时，写接口需要带 Token。
def _catalog_or_503():
    if CORAL_DB is None:
        raise HTTPException(503, "珊瑚图鉴数据库不可用（scripts/coral_catalog.py 初始化失败）")
    return CORAL_DB


@app.get("/corals")
def corals_list(q: str = "", genus: str = "", group: str = "", level: str = "",
                featured: bool = None, limit: int = 50, offset: int = 0,
                order: str = "seq"):
    """图鉴列表（分页 + 关键词搜索）。例：/corals?q=鹿角&limit=20"""
    total, items = _catalog_or_503().list_items(
        q=q, genus=genus, group=group, level=level, featured=featured,
        limit=limit, offset=offset, order=order)
    return JSONResponse({"ok": True, "total": total, "count": len(items),
                         "offset": offset, "limit": limit, "items": items})


@app.get("/corals/stats")
def corals_stats():
    """图鉴统计（总数/属数/科数/分组/属清单）—— 页面「已收录 N 种」用它。"""
    return JSONResponse({"ok": True, **_catalog_or_503().stats()})


@app.get("/corals/export")
def corals_export():
    """导出全部条目为 JSON（改完可直接 POST /corals/import 传回来）。"""
    return JSONResponse({"schema": 1, "items": _catalog_or_503().export_items()})


@app.post("/corals/import")
async def corals_import(file: UploadFile = File(...), overwrite: bool = True,
                        merge: bool = True):
    """批量上传：JSON 数组 / {"items": [...]} / CSV / TSV。

    表头中英文都认，例如：中文名,拉丁名,属,科,分布,描述,白化敏感度,造礁,精选

    · merge=True（默认）：只更新文件里**实际出现**的列，其余字段保留库中原值
      —— 只传「中文名 + 描述」两列不会清空该条目的其他字段。
    · merge=false：整行替换（旧行为；文件缺的列会写成空值）。
    · overwrite=false：只补缺失项，已存在的 id 跳过。
    """
    blob = await file.read()
    if not blob:
        raise HTTPException(400, "空文件")
    try:
        r = _catalog_or_503().import_upload(file.filename or "upload.json", blob,
                                           overwrite=overwrite, merge=merge)
    except Exception as e:
        raise HTTPException(400, f"解析失败：{type(e).__name__}: {e}")
    return JSONResponse({"ok": True, **r})


@app.post("/corals/seed")
def corals_seed(overwrite: bool = False):
    """把仓库里的种子数据补进库（默认只补缺失项，不覆盖你自己改过的条目）。"""
    return JSONResponse({"ok": True,
                         **_catalog_or_503().seed_import(overwrite=overwrite)})


@app.post("/corals")
def corals_add(payload: dict):
    """新增/覆盖一条。字段名中英文都认（中文名/拉丁名/属/分布/描述/白化敏感度/造礁/精选…）。"""
    try:
        item, created = _catalog_or_503().add_item(payload or {})
    except Exception as e:
        raise HTTPException(400, f"{type(e).__name__}: {e}")
    return JSONResponse({"ok": True, "created": created, "item": item})


@app.get("/corals/{item_id}")
def corals_get(item_id: str):
    item = _catalog_or_503().get_item(item_id)
    if not item:
        raise HTTPException(404, f"没有这个条目：{item_id}")
    # 同时给出 items/total：老版本网页端/小程序端的成功判定只看 {items,total}，
    # 少了这两个键会把单条请求误判成失败（表现为点进种类看不到详情、被退回上一页）。
    # 多带两个键对视图与后台都无副作用。
    return JSONResponse({"ok": True, "item": item, "items": [item], "total": 1})


@app.put("/corals/{item_id}")
def corals_update(item_id: str, payload: dict):
    item = _catalog_or_503().update_item(item_id, payload or {})
    if not item:
        raise HTTPException(404, f"没有这个条目：{item_id}")
    return JSONResponse({"ok": True, "item": item})


@app.delete("/corals/{item_id}")
def corals_delete(item_id: str):
    if not _catalog_or_503().delete_item(item_id):
        raise HTTPException(404, f"没有这个条目：{item_id}")
    return JSONResponse({"ok": True, "deleted": item_id})


# ---------------------------------------------------------------- 智能管护 Agent（v2 服务层）
# 说明：这是一层**附加**能力，挂在 /agent/v2/*，原有 /analyze、/assess/gb、
# /report/download 等接口的字段与语义一字未改 —— APP 前端不改也能继续跑；
# 想把识别升级成 Agent 编排，只改调用地址即可（返回里带 appPayload 兼容旧字段）。
def _agent_deps() -> dict:
    """把既有模型能力以「工具函数」形式注入 Agent 层（依赖倒置，避免循环导入）。"""

    def segment_cover(img):
        pred, cls_frac, grp = SEG.segment(img)
        coral_total = grp.get("alive", 0) + grp.get("bleached", 0) + grp.get("dead", 0)
        cover = {
            "alivePct": round(grp.get("alive", 0.0), 6),
            "bleachedPct": round(grp.get("bleached", 0.0), 6),
            "deadPct": round(grp.get("dead", 0.0), 6),
            "algaePct": round(grp.get("algae", 0.0), 6),
            "substratePct": round(grp.get("substrate", 0.0), 6),
            "seagrassPct": round(grp.get("seagrass", 0.0), 6),
            "coralTotalPct": round(coral_total, 6),
            "bleachingShareOfCoral": round((grp.get("bleached", 0.0) / coral_total) if coral_total else 0.0, 6),
        }
        groups = {GROUP_CN.get(g, g): round(v, 6) for g, v in
                  sorted(grp.items(), key=lambda kv: -kv[1])}
        return {"cover": cover, "groups": groups, "pred": pred,
                "topClasses": [{"name": k, "pct": round(v, 6)}
                               for k, v in sorted(cls_frac.items(), key=lambda kv: -kv[1])[:8]],
                "coralPixels": round(float((pred > -1).mean()), 4),
                "model": (SEG.name if hasattr(SEG, "name") else "segformer_coralscapes")}

    def bleach(img):
        return classify_bleaching(img)

    def genus(img, pred):
        return classify_coral_region(img, pred)

    info = {
        "segment": getattr(SEG, "name", "segformer_coralscapes") if SEG else None,
        "bleach": (BLEACH or {}).get("name") if BLEACH else None,
        "bleachAlt": (BLEACH_ALT or {}).get("name") if BLEACH_ALT else None,
        "species": (SPECIES or {}).get("classes") and "BioCLIP-2 ViT-L/14 (种级扩展)",
        "device": DEVICE,
    }
    return {"segment_cover": segment_cover, "bleach": bleach, "classify_genus": genus,
            "modelInfo": info}


def _register_agent(app_obj):
    global AGENT_RT
    try:
        from agent.api import build_router
        from agent.runtime import AgentRuntime
        AGENT_RT = AgentRuntime(deps=_agent_deps())
        app_obj.include_router(build_router(_agent_deps(), runtime=AGENT_RT))
        print("[Agent] 已挂载 /agent/v2/*（感知接入 / 规划调度 / 研判 / 告警 / 复核 / 报告）")
        print("[Agent] 旧 /analyze 已升级为 Agent 编排（响应同形 + agent 扩展块）")
    except Exception as e:
        AGENT_RT = None
        print(f"[Agent] 未启用：{type(e).__name__}: {e}")


_register_agent(app)


# ---------------------------------------------------------------- 启动预热
# 模型冷加载（分割/白化/探针/YOLO 计数）要 30~90 秒，用户首次上传会撞上前端
# 45 秒硬超时报"识别失败"。服务起来后立刻后台跑一次完整编排，把所有模型
# 烤热，让首次真实请求进入热状态（实测热态 ~2.4s）。
_APP_WARM = {"state": "pending", "startedAt": None, "finishedAt": None, "error": None}

# 全局推理锁：GPU 仅 8GB 且常驻模型已占 ~90%，warmup 与用户请求并发推理会 OOM。
# 所有走 GPU 的推理（analyze 主路径 + 预热）必须串行；排队由线程池自然完成。
import threading as _threading
from agent.locks import INFER_LOCK as _INFER_LOCK  # 与 /agent/v2/chat 带图推理共享同一把锁


def _warmup_worker():
    def _job():
        _APP_WARM["state"] = "running"
        _APP_WARM["startedAt"] = time.time()
        try:
            if AGENT_RT is None:
                _APP_WARM["state"] = "skipped"
                return
            # 1) 拉一张内置样本（服务刚启动还没 bind 时重试；失败用生成图兜底）
            img_bytes = None
            import urllib.request as _u
            for _try in range(12):
                try:
                    with _u.urlopen("http://127.0.0.1:8000/sample?cat=CORAL&index=0", timeout=15) as r:
                        img_bytes = r.read()
                    break
                except Exception:
                    time.sleep(2.5)
            if not img_bytes:
                import numpy as _np
                from PIL import Image as _Img
                import io as _io
                arr = _np.zeros((640, 640, 3), dtype="uint8")
                arr[:, :, 0] = 40; arr[:, :, 1] = 120; arr[:, :, 2] = 90
                buf = _io.BytesIO(); _Img.fromarray(arr).save(buf, "JPEG")
                img_bytes = buf.getvalue()
            req = {"kind": "image", "imageBytes": img_bytes, "lat": 16.834, "lon": 112.338,
                   "year": 2026, "pointId": "warmup", "question": "", "report": False,
                   "source": "warmup"}
            with _INFER_LOCK:
                AGENT_RT.run(req)
            _APP_WARM["state"] = "ready"
        except Exception as e:
            _APP_WARM["state"] = "error"
            _APP_WARM["error"] = f"{type(e).__name__}: {e}"
        finally:
            _APP_WARM["finishedAt"] = time.time()
            print(f"[Warmup] 状态={_APP_WARM['state']} 耗时="
                  f"{round((_APP_WARM['finishedAt'] or 0) - (_APP_WARM['startedAt'] or 0), 1)}s"
                  f" {'err=' + str(_APP_WARM['error']) if _APP_WARM['error'] else ''}", flush=True)

    _threading.Thread(target=_job, daemon=True, name="model-warmup").start()


_warmup_worker()


@app.get("/warmup")
def warmup_status():
    """预热状态：前端可在上传前提示「模型加载中」，避免首请求超时的困惑。"""
    return _APP_WARM


@app.get("/report/download")
def report_download_get(kind: str = "zh", format: str = "pdf",
                        analysisId: str = "", pointId: str = ""):
    """原生下载入口（供 <a download> 直接用，避免前端 fetch+blob 被预览面板拦截）。

    优先取指定研判记录；没有则取最近一次。找不到就明确提示，而不是返回空文件。
    """
    try:
        from agent import memory as _amem
        rec = _amem.get_analysis(analysisId) if analysisId else _amem.latest_analysis(pointId or None)
    except Exception:
        rec = None
    if not rec:
        raise HTTPException(404, "还没有可导出的研判记录，请先完成一次识别")
    files = ((rec.get("result") or {}).get("report") or {}).get("files") or {}
    key = f"{'zh' if str(kind).startswith('zh') else 'en'}_{'pdf' if format == 'pdf' else 'html'}"
    f = files.get(key)
    if not f:
        raise HTTPException(404, f"该记录没有 {key}，请重新生成报告")
    p = ROOT / "web" / "reports" / f["file"]
    if not p.exists():
        raise HTTPException(404, "报告文件已丢失，请重新生成")
    media = "application/pdf" if format == "pdf" else "text/html; charset=utf-8"
    return FileResponse(str(p), media_type=media, filename=f["file"])


# ---------------------------------------------------------------- 网页版（H5）
# 把 web/ 目录挂到根路径：同一个进程、同一个端口，手机与电脑浏览器打开
#   http://<本机IP>:8000/  即可用完整服务（识别 + 环境 + 研判 + 中英报告）。
# ⚠️ 必须放在**所有 API 路由之后**：Starlette 按注册顺序匹配，前面的 /analyze 等
#    接口会优先命中，只有其它路径才落到静态文件。
WEB_DIR = ROOT / "web"
APP_MP = WEB_DIR / "index-mp.html"
if APP_MP.exists():
    @app.get("/", include_in_schema=False)
    def home_app():
        """打开根路径即蓝珊 APP（手机样式、底部导航）；原网页版仍在 /index.html。"""
        return FileResponse(APP_MP, media_type="text/html")
if WEB_DIR.exists():
    from fastapi.staticfiles import StaticFiles
    app.mount("/", StaticFiles(directory=str(WEB_DIR), html=True), name="web")
    print(f"[网页版] 已挂载 {WEB_DIR}")
    print("         本机访问: http://127.0.0.1:8000/")
    print("         手机访问: http://<电脑局域网IP>:8000/  （需同一 Wi-Fi；摄像头需 HTTPS）")
else:
    print(f"[网页版] 未找到 {WEB_DIR}（只有 API，无网页界面）")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=8000)
    ap.add_argument("--use-degradinv", action="store_true",
                    help="使用退化不变性微调权重（实验性，未校准，会高估覆盖率约 13 个百分点）")
    args = ap.parse_args()
    print(f"设备: {DEVICE}")
    load_models(prefer_degradinv=args.use_degradinv)

    # ---- 安全提示：把暴露面说清楚（默认安全策略见 _access_guard）----
    exposed = args.host not in ("127.0.0.1", "localhost", "::1")
    if exposed:
        lines = [
            "",
            "=" * 72,
            f"⚠️  正在监听 {args.host}:{args.port} —— **同网段的其它设备都能访问**。",
            "    当前默认防护：",
            "      · 读接口（/health、/corals、网页）随便用；",
            "      · 写接口（/corals/import、/corals/seed）**只允许本机**；",
            f"      · 推理接口（/analyze）可用，但限流 {RATE_LIMIT} 次/分钟/IP。",
            "    若在不可信网络（校园网 / 公共 Wi-Fi / VPN 网段），建议二选一：",
            "      A. 只给本机用：--host 127.0.0.1（然后按 docs/网页版部署指南.md 用隧道/反代对外）",
            "      B. 加 Token：set CORAL_API_TOKEN=<随机串> 再启动（客户端带 X-API-Token 或 ?token=）",
            "    端口自查：netstat -ano | findstr :%d" % args.port,
            "=" * 72,
        ]
        print("\n".join(lines))
    else:
        print(f"已按安全模式监听 {args.host}:{args.port}（仅本机可访问）")

    uvicorn.run(app, host=args.host, port=args.port, log_level="info")
