# 珊海智护：织就珊瑚生态保护盾甲

> **AI 驱动的珊瑚礁智能监测与保育决策支持系统**
> 上传一张水下照片，数秒内得到覆盖率、白化分级、珊瑚种级鉴别与可视化保育报告。
> 对标中科院南海所「瑶华」大模型的级联范式，差异化定位在**种级鉴别 + 轻量部署 + 国标研判闭环**。

![网页版首页](docs/screenshots/01-web-home.png)

## 核心指标（v17 生产口径，均与 `data/agent/metrics.json` 一致）

| 模块 | 核心指标 | 口径 |
|---|---|---|
| 白化判读 | **准确率 90.0%**（precision 87.5% / recall 85.7% / F1 86.6%） | NOAA-PIFSC-ESD 官方独立测试集 1,560 张 |
| 珊瑚种级鉴别 | **952 种，top-1 68.6% / top-3 81.0%，属级 77.8%** | 46,852 张语料，4,764 张无泄漏留出测试集，8 视角 TTA |
| 底质分割 | 40 类逐像素量化 + 多视角 TTA | Coralscapes 基准，mIoU 0.548（论文值，本机未重测） |
| 气候热压力 | **1985–2026（42 年）** NOAA CRW 5km 官方产品 | HotSpot 逐日按 CRW 定义精确重算 DHW，与官方误差 0.00 |
| 遥感融合 | 南海 + 珊瑚金三角 **39 个真实站点** | NOAA CRW 卫星粗筛 → 复核优先级 → 现场精判闭环 |
| 全流程耗时 | 服务端热态约 **1.5 秒** | RTX 5060 8GB 实测 |

---

## 一、这是什么

面向珊瑚礁保育的**「识别 → 研判 → 报告」一体化系统**。用户上传照片后，自动完成：

拍摄质量闸门 → 珊瑚个体检测 → 40 类底质语义分割 → 白化四级判读 → 952 种珊瑚种级鉴别 → NOAA 气候热压力耦合 → GB/T 45025-2024 国标研判 → 中英可视化报告。

系统同时提供**网页版**（深度使用 + 内嵌 AI 问答）、**APP 版 H5**（移动端识别/科普）与**开放 API**。AI 只替代人眼读取照片（把白化/覆盖/属种读成数字），国标规定的站位布设、多时相监测等专业步骤仍按标准执行，输出定位为**决策支持参考**，不构成认证结论。

![APP 版首页](docs/screenshots/02-app-home.png)

---

## 二、技术架构

### 2.1 级联流水线（检测引导分割、分割约束识别）

```
用户上传照片
  → ① 拍摄质量闸门（对比度/模糊/曝光，不可用图拦截）
  → ② 珊瑚个体检测（YOLOv9c：定位/计数/空间先验）
  → ③ 底质语义分割（SegFormer-B2 · 40 类逐像素量化，多视角 TTA）
  → ④ 种级鉴别（v17：MobileNetV3-Small 端到端 + SubCenter-ArcFace，8 视角 TTA）
  → ⑤ 环境耦合（NOAA CRW 1985–2026 热压力序列 + 官方白化预警等级 BAA）
  → ⑥ 研判引擎（GB/T 45025-2024 六步八项指标 + 气候耦合修复优先级）
  → ⑦ 产出（中英可视化报告 / Agent 研判留痕 / AI 科普问答）
```

采用级联而非端到端大模型的理由：各环节职责单一、可独立评测替换；分割约束种级候选范围抑制误判；全流程可在**单卡 8GB** 本地推理，不依赖外部大模型 API。

种级判定的主路径是 v17 端到端头，BioCLIP 三路融合保留为**回退路径**，保证始终给出唯一 top-1 物种结论。

### 2.2 与「瑶华」大模型的对照

| 维度 | 瑶华 1.0（中科院南海所） | 珊海智护 |
|---|---|---|
| 技术路线 | YOLO11s → SAM → Qwen2-VL 微调 | YOLOv9c → SegFormer-B2 → v17 端到端种级头 |
| 识别粒度 | 属级（43 属，88%） | **种级（952 种，top-3 81.0% / 属级 77.8%）** |
| 白化判读 | 未作为独立能力输出 | **四级判读 + 双模型共识，90.0%** |
| 覆盖率量化 | 依赖 SAM 分割后统计 | 40 类逐像素自动量化 + 多视角 TTA |
| 国标研判 | 无 | **GB/T 45025-2024 内置引擎** |
| 环境耦合 | 无 | **NOAA CRW 1985–2026 逐日热压力 + 遥感粗筛** |
| 部署门槛 | 机构级大模型算力 | **单卡 8GB，自主可控** |
| 可审计性 | 未公开 | Agent 全轨迹留痕 |

我们同构实现了瑶华「检测引导分割」的级联范式，并在种级粒度、白化量化、国标闭环、轻量部署上形成差异化。服务层预留 `CORAL_LLM_BASE / CORAL_LLM_KEY` 环境变量，可随时接入多模态大语言模型做自然语言礁况解读。

### 2.3 部署架构

```
手机 / 浏览器 / 小程序 → HTTPS（域名 + 备案）
  → 云服务器（1×GPU 8GB）+ Docker
      ├─ FastAPI 服务 :8000（识别 / 问答 / 报告全能力）
      └─ nginx :443（静态 + 反向代理）
```

代码约 95MB（Python 约 7,300 行 + 前端约 8,300 行）；最小可运行部署包约 **2.5GB**（代码 + 推理必需权重）；含环境 Docker 镜像约 8GB。启动预热约 20 秒进入热态。本仓库收录核心代码、前端、轻量权重与接口，**大型底座模型与原始数据集不在仓库内**，按下方脚本重建。

![管护工作台](docs/screenshots/04-console.png)

---

## 三、核心模型

| # | 模型 | 用途 | 数据 / 效果 |
|---|---|---|---|
| 1 | 拍摄质量闸门 | 拦截不可用影像 | 规则引擎（非学习模型），仙本那实拍标定 |
| 2 | YOLOv9c | 个体检测/计数/空间先验 | 本地标注集约 659MB，毫秒级 |
| 3 | SegFormer-B2 | 40 类底质逐像素分割 | Coralscapes，mIoU 0.548（论文值） |
| 4 | NOAA 微调 ViT + Beit 共识 | 白化四级判读 | NOAA 7,289 训练 / 1,560 测试，**90.0%** |
| 5 | **v17 端到端种级头** | **952 种**种级鉴别 | MobileNetV3-Small + SubCenter-ArcFace + SWA + MixUp，46,852 张，top-1 68.6% |
| 6 | BioCLIP 三路融合 | 种级回退路径 | 线性探针 + kNN + 零样本，保证唯一 top-1 结论 |
| 7 | Agent（ReAct · 7 工具） | 自主研判编排 | 规则+工具编排，全轨迹留痕 |
| 8 | AI 问答（KB + 联网） | 科普问答/带图提问/来源 | 47 条精编知识 + 三引擎并行检索 |
| 9 | NOAA CRW 模块 | 热压力/预警等级/时间窗 | 1985–2026 官方 5km 产品 |
| 10 | 遥感融合模块 | 卫星粗筛 + 传感器/摄像头融合 | 南海/珊瑚金三角 39 站点，`/fusion/*` 接口 |
| 11 | GB/T 45025 引擎 | 六步八项国标研判 | 规则引擎，气候耦合优先级 |
| 12 | 报告生成引擎 | 结论先行的中英可视化报告 | HTML + PDF，图表化 |

> 对外常说的「三模型」指白化主 + 白化副 + 分割；加上种级识别共 **4 个**核心模型。

**精度保障的关键设计**：
- 白化采用**双模型共识**（主模型微调 ViT + Beit 3-class），一致才判定、不一致提示人工复核；
- 种级 v17 采用 **SubCenter-ArcFace**（K=3, s=30, m=0.35, λ=0.35）强化近缘种类间可分性，配合 **MixUp(α=0.2)** 与 **SWA**（第 18 轮起），320px 输入，30 epoch；
- 评测用 **8 视角 TTA**（原图 + 0.85/0.70 中心裁切 + 各自水平翻转），单视角 66.39% → 8 视角 68.60%；
- 长棘海星检测滑窗批量化（输出与逐 tile 推理数学一致，803ms → 539ms）；
- 权重自检：检测"非有限值 + 全零张量"，避免断点续传写坏模型（曾踩坑并修复）。

---

## 四、目录结构

```
CODE/
├── scripts/                       推理服务 / 模型适配 / Agent 编排 / 国标 / 训练
│   ├── serve_fusion.py            主服务（/analyze、/agent/v2/*、/report/download）
│   ├── noaa_live.py               NOAA CRW 实时 + 42 年档案取数
│   ├── remote_fusion.py           ★ 遥感融合：粗筛 / 上下文 / 训练信号
│   ├── agent/                     ★ 智能管护 Agent 层
│   │   ├── runtime.py             感知→规划→执行→反思→闭环
│   │   ├── species_id.py          种级鉴别（v17 端到端头 + BioCLIP 回退）
│   │   ├── cots_detector.py       长棘海星滑窗检测（批量化优化）
│   │   ├── chat.py / knowledge.py / websearch.py   AI 问答（KB + 联网 + 来源）
│   │   ├── api.py / tools.py      /agent/v2/* 接口 + 工具注册表
│   │   └── locks.py               全局推理锁（防 OOM）
│   ├── train_noaa_bleach.py       ★ NOAA 白化微调（GPU）
│   ├── fetch_species_corpus.py    图鉴语料抓取（iNaturalist + GBIF）
│   ├── update_noaa_2026.py        NOAA 2026 分块抓取 + 断点续传
│   ├── gb_assessment.py           GB/T 45025-2024 研判
│   └── report_export.py           中英报告 HTML/PDF 导出
├── web/                           网页版 / APP H5 / 管护工作台
│   ├── index.html                 网页版（蓝色主题 + 内嵌 AI 问答）
│   ├── console.html               智能管护工作台
│   ├── mp/                        移动端 H5（识别 / 科普 / AI 对话）
│   └── assets/mascot.png          蓝珊精灵 IP 形象
├── docs/                          技术文档 + screenshots/
├── data/agent/                    ★ 训练好的轻量权重与指标（进仓库）
│   ├── species_probe.npz          种级探针权重
│   ├── cots_probe.joblib          长棘海星探针
│   ├── metrics.json               ★ 实测指标唯一数据源（驱动前端文案自动同步）
│   └── kb.json                    47 条知识库
└── requirements-open.txt          Python 依赖
```

> `MODELS/`（底座大模型）、`data/raw/`（原始数据集）、`data/fauna_corpus/`（训练语料）、`web/reports/`（生成报告）等大文件**不在仓库内**，按下方脚本重建。

---

## 五、快速开始

### 5.1 环境

- Python 3.13 + PyTorch 2.11（CUDA 12.8），推荐 8GB 以上显存
- `D:/coral-venv` 或自建 venv：`pip install -r CODE/requirements-open.txt`

### 5.2 下载底座模型与数据（仓库外资源）

```bash
# 底座模型（BioCLIP / SegFormer / 白化 ViT / Beit）— 脚本自动下载并校验权重
python CODE/scripts/fetch_bioclip_visual.py
python CODE/scripts/cache_noaa.py

# 种级图鉴语料（可选，用于重训）
python CODE/scripts/fetch_species_corpus.py --per-species 16 --workers 8
```

### 5.3 启动服务

```bash
cd CODE
set HF_HOME=D:/coral-cache/hf
D:/coral-venv/Scripts/python.exe scripts/serve_fusion.py --host 0.0.0.0 --port 8000
```

打开 `http://127.0.0.1:8000/`（APP 版）或 `/index.html`（网页版）或 `/console.html`（工作台）。

### 5.4 主要接口

| 端点 | 功能 |
|---|---|
| `POST /analyze` | 识别（覆盖率/白化/种级），原始版 |
| `POST /agent/v2/analyze/app` | APP 版研判入口（含种级/气候/优先级/报告） |
| `POST /agent/v2/chat` | AI 科普问答（支持带图 + 来源） |
| `GET /fusion/screen` | 遥感粗筛：按卫星热压力 + 历史告警给站点排复核优先级 |
| `GET /fusion/context` | 遥感 + 传感器 + 摄像头统一上下文 |
| `GET /fusion/training-signal` | 遥感/传感器数据反哺训练的信号 |
| `GET /warmup` | 预热状态（启动后约 20 秒 ready） |
| `POST /report/download` | 中英报告 HTML/PDF 下载 |
| `GET /health` | 服务与模型状态 |

---

## 六、实测结果（如实记录，不虚构）

| 项目 | 结果 | 复现方式 |
|---|---|---|
| 白化判读（NOAA 官方测试集） | 官方基线 86.3% → **微调后 90.0%**，F1 86.6% | `python scripts/eval_noaa_test.py --trained` |
| 种级鉴别（v17，无泄漏留出集） | **952 类，top-1 68.6% / top-3 81.0% / 属级 77.8%** | 8 视角 TTA，4,764 张留出图 |
| 种级迭代曲线 | v13 36.5% → v14 60.0% → v15 63.2% → v16 67.4% → **v17 68.6%** | 见训练报告 |
| 长棘海星检测优化 | 803ms → 539ms（输出一致） | 分阶段 trace `?tier=pro` |
| 端到端自测 | 24/24 PASS | `python scripts/test_agent_v2.py` |

v17 训练配置：MobileNetV3-Small，952 类 / 46,852 张，30 epoch，320px 输入，CE + SubCenter-ArcFace（K=3, s=30, m=0.35, λ=0.35）+ MixUp(α=0.2) + SWA（第 18 轮起）；白化 lr 2e-5、batch 32、AMP 混合精度、类别权重 (0.80, 1.32)，按验证集 F1 选最佳轮次。

---

## 七、使用边界

1. 白化判读与覆盖率量化的对象是照片，不能替代逐株现场普查与多时相监测；
2. 种级 top-1 受训练样本分布制约：常见种（≥40 张）约 64.6%，稀有种（<10 张）约 38.4%，正式记录建议专家按骨骼形态复核；
3. 覆盖率基于标准样方口径，广角鱼眼照片会低估，建议 1m² 样框拍摄；
4. 气候网格 5km 分辨率，离岸小礁盘存在插值误差；NOAA 数据滞后约 20 天；
5. **遥感只反映热压力，不等于现场白化**：浑浊水域卫星判读置信度会下调，种级/白化比例必须以水下影像与传感器复核为准；
6. 联网问答受搜索引擎反爬限制，个别问题可能无来源（宁缺毋滥）；
7. 全部输出定位为决策支持参考，不构成 GB/T 45025-2024 认证结论。

---

## 八、许可与致谢

数据集：NOAA Coral Reef Watch / PIFSC ESD（公有领域）、Coralscapes（EPFL-ECEO）、iNaturalist（研究级 CC）、GBIF（开放数据）。底座模型：BioCLIP（imageomics）、SegFormer（NVIDIA）。谨致谢意。

本项目为技术研发与保育决策支持用途。

---

*所有指标均为仓库实测数据，可复现；指标唯一数据源见 `CODE/data/agent/metrics.json`，前端「模型能力与使用边界」和科普「技术引擎」面板由 `scripts/sync_model_metrics.py` 自动同步。*
