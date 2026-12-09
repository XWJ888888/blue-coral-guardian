#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""玄玑 · 专业研判工作台（七专家）。

架构对齐科研院所珊瑚礁保育大模型（瑶华 / CoralVQA / YH-MINER / ShorelineGLM）：
  - 通用认知底座 + 垂直领域引擎 —— LLM 负责语言组织，领域结论由知识底座与纯函数裁决；
  - MoE 式多专家分区 —— 七个专家各自有结构化输入与判读口径，按需路由；
  - 图像→视觉探针→结构化证据→领域推理→可溯源结论的证据总线（VQA 范式）；
  - KAG 确定性硬约束推理 —— 阈值/分级/恢复率用纯函数算，LLM 只做跨指标综合解读；
  - NOAA CRW 决策支持范式 —— 先给预警等级，再给可执行的响应动作，科研图叠加当年实测与 42 年历史。

铁律：等级来自知识底座真实口径（GB/T 45025-2024、NOAA CRW、图鉴），
      不臆造阈值；无依据的推算显式标注「项目建议口径，非国标」；
      LLM 不得改动任何确定性数值与等级，只做可证伪的跨指标关联。
"""
from __future__ import annotations

import json
import time
import urllib.request
from pathlib import Path

from . import config as C, retrieve, engine, evidence as EV
from . import charts as CH
from . import sites as SITES_MOD

# noaa_live 位置兼容：本地 CODE/scripts，服务器 /www/blue-san/scripts
import sys
for _p in (C.CODE_ROOT / "scripts", C.CODE_ROOT.parent / "scripts",
           Path("/www/blue-san/scripts")):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))
try:
    import noaa_live as NL
except Exception:
    NL = None

# ---------------------------------------------------------------- 专家注册表
# fields: key,label,type(number|select),options,default,unit,help
FLOWS = [
    {
        "id": "perceive", "name": "影像联合研判", "icon": "V",
        "desc": "上传水下影像 + 提问，先把画面量化为结构化证据，再按六种专业视角联合研判（对标 CoralVQA / 瑶华范式）",
        "basis": "image-evidence · kb:gb-indicators · kb:crw-dhw · kb:bio-cots",
        "fields": [
            {"key": "question", "label": "关注问题", "type": "select",
             "options": ["这片礁区整体状况如何", "画面里有敌害吗", "珊瑚是否白化、严重吗", "该如何处置与修复"], "default": "这片礁区整体状况如何"},
            {"key": "region", "label": "所在礁域", "type": "select",
             "options": ["西沙", "南沙", "中沙", "海南近岸", "未知"], "default": "西沙"},
        ],
    },
    {
        "id": "health", "name": "礁区健康诊断", "icon": "H",
        "desc": "按 GB/T 45025-2024 指标级→站位级→修复区级三级评估，识别限制因子",
        "basis": "kb:gb-indicators · kb:gb-three-level · kb:bio-bleach-level",
        "fields": [
            {"key": "liveCover", "label": "活珊瑚覆盖度", "type": "number", "default": 32, "unit": "%", "help": "调查单元内活珊瑚占底质面积比例"},
            {"key": "baselineCover", "label": "修复前本底覆盖度", "type": "number", "default": 22, "unit": "%", "help": "无修复本底可填 0，将标注不可评估"},
            {"key": "targetCover", "label": "修复目标覆盖度", "type": "number", "default": 45, "unit": "%", "help": "参照点或项目目标值"},
            {"key": "bleachRate", "label": "珊瑚白化率", "type": "number", "default": 12, "unit": "%", "help": "出现白化的个体占活珊瑚总数比例"},
            {"key": "mortality", "label": "珊瑚死亡率", "type": "number", "default": 4, "unit": "%", "help": "死亡珊瑚占原有珊瑚比例"},
            {"key": "algaeCover", "label": "大型藻类覆盖度", "type": "number", "default": 18, "unit": "%", "help": "藻类覆盖上升常指示植食鱼减少与营养盐输入"},
            {"key": "diseaseRate", "label": "珊瑚病害发生率", "type": "number", "default": 1.2, "unit": "%", "help": "具坏死边界/推进带的病灶比例，非白化"},
            {"key": "speciesCount", "label": "造礁石珊瑚种类数", "type": "number", "default": 28, "unit": "种", "help": "同一调查单元记录的种数"},
        ],
    },
    {
        "id": "thermal", "name": "热压力与白化预警", "icon": "T",
        "desc": "调 NOAA CRW 1985–2026 逐格点档案，按官方 BAA 等级给出响应动作",
        "basis": "kb:crw-dhw · kb:crw-baa · noaa-live",
        "fields": [
            {"key": "site", "label": "礁区", "type": "select", "options": SITES_MOD.SITE_OPTIONS, "default": "西沙·永乐环礁"},
            {"key": "year", "label": "年份", "type": "number", "default": 1998, "unit": "年", "help": "档案范围 1985–2026"},
        ],
    },
    {
        "id": "cots", "name": "敌害暴发处置", "icon": "C",
        "desc": "长棘海星检出后的取食压力估算与清除作业流程（含安全与禁忌）",
        "basis": "kb:bio-cots · fauna:fauna-acanthaster-planci",
        "fields": [
            {"key": "density", "label": "检出密度", "type": "number", "default": 6, "unit": "只/100m²", "help": "样带或样方内统计的成体密度"},
            {"key": "area", "label": "受影响面积", "type": "number", "default": 5, "unit": "ha", "help": "1 ha = 10000 m²"},
            {"key": "stage", "label": "个体阶段", "type": "select", "options": ["成体为主", "幼体为主", "成幼混合"], "default": "成体为主"},
        ],
    },
    {
        "id": "restore", "name": "修复方案推荐", "icon": "R",
        "desc": "依据底质、白化史与水流条件生成技术路线、种苗与时间窗建议",
        "basis": "kb:res-nursery · kb:res-artificial · kb:bio-restore · kb:gb-species",
        "fields": [
            {"key": "substrate", "label": "底质状况", "type": "select", "options": ["健康硬底", "碎石底", "坍塌砂底"], "default": "碎石底"},
            {"key": "heatHistory", "label": "历史白化频率", "type": "select", "options": ["低", "中", "高"], "default": "中"},
            {"key": "flow", "label": "水流交换", "type": "select", "options": ["良好", "一般", "滞流"], "default": "良好"},
            {"key": "goal", "label": "修复目标", "type": "select", "options": ["提高覆盖率", "恢复物种多样性", "快速固底"], "default": "提高覆盖率"},
        ],
    },
    {
        "id": "species", "name": "物种鉴定与生态适配", "icon": "S",
        "desc": "形态启发式研判属种，叠加礁域地理先验、抗逆性与保护级别",
        "basis": "kb:tax-acropora · kb:tax-porites · prior:regions · kb:law-china",
        "fields": [
            {"key": "morph", "label": "群体形态", "type": "select", "options": ["分枝状/桌形", "团块状巨大", "迷宫状纹路", "蜂窝状杯体", "软体随水摇曳", "单体大花伴小丑鱼"], "default": "分枝状/桌形"},
            {"key": "region", "label": "所在礁域", "type": "select", "options": ["西沙", "南沙", "中沙", "海南近岸", "珊瑚三角区", "珊瑚金三角"], "default": "西沙"},
            {"key": "color", "label": "现场颜色", "type": "select", "options": ["棕褐", "鲜艳荧光", "苍白/白化", "灰绿覆藻"], "default": "棕褐"},
        ],
    },
    {
        "id": "monitor", "name": "监测方案设计", "icon": "M",
        "desc": "按调查目标与规模输出方法组合、指标清单、质控与多时相周期",
        "basis": "kb:gb-indicators · kb:mon-transect · kb:mon-quadrat · kb:gb-quality-control",
        "fields": [
            {"key": "goal", "label": "调查目标", "type": "select", "options": ["修复前本底调查", "修复过程监测", "修复效果评估"], "default": "修复效果评估"},
            {"key": "scale", "label": "修复区规模", "type": "number", "default": 5, "unit": "ha", "help": "影响站位数量与样带布设"},
            {"key": "frequency", "label": "年度调查频次", "type": "select", "options": ["每年 1 次", "每年 2 次", "每季度 1 次"], "default": "每年 1 次"},
        ],
    },
]
FLOW_MAP = {f["id"]: f for f in FLOWS}

# 站点坐标由单一注册表派生（扩展新海域只改 sites.py）
SITE_COORD = SITES_MOD.SITE_COORD

# ---------------------------------------------------------------- 工具函数
def _num(v, default=0.0):
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def _grade(score: float) -> dict:
    """通用四级量表：≥0.85 优 / ≥0.7 良 / ≥0.5 中 / 其余 差。"""
    if score >= 0.85:
        return {"level": 4, "label": "优", "color": "green"}
    if score >= 0.70:
        return {"level": 3, "label": "良", "color": "blue"}
    if score >= 0.50:
        return {"level": 2, "label": "中", "color": "amber"}
    return {"level": 1, "label": "差", "color": "red"}


def _metric(name, value, unit, status, basis, hint=""):
    return {"name": name, "value": value, "unit": unit,
            "status": status, "basis": basis, "hint": hint}


def _action(priority, item, basis):
    return {"priority": priority, "item": item, "basis": basis}


# ---------------------------------------------------------------- 专家 1：健康诊断
def _health(i):
    live = _num(i.get("liveCover"), 32)
    base = _num(i.get("baselineCover"), 22)
    target = _num(i.get("targetCover"), 45)
    bleach = _num(i.get("bleachRate"), 12)
    mort = _num(i.get("mortality"), 4)
    algae = _num(i.get("algaeCover"), 18)
    dis = _num(i.get("diseaseRate"), 1.2)
    spp = int(_num(i.get("speciesCount"), 28))

    cover_score = min(1.0, live / max(target, 1))
    bleach_score = 1.0 if bleach < 10 else (0.75 if bleach < 30 else (0.45 if bleach < 60 else 0.15))
    mort_score = 1.0 if mort < 5 else (0.7 if mort < 15 else 0.3)
    algae_score = 1.0 if algae < 10 else (0.7 if algae < 25 else 0.35)
    dis_score = 1.0 if dis < 1 else (0.7 if dis < 5 else 0.3)
    spp_score = min(1.0, spp / 40)
    scores = {"活珊瑚覆盖度": cover_score, "白化率": bleach_score, "死亡率": mort_score,
              "大型藻类覆盖度": algae_score, "病害发生率": dis_score, "种类数": spp_score}
    avg = sum(scores.values()) / len(scores)
    grade = _grade(avg)
    limit = min(scores, key=scores.get)

    recovery = None
    if target > base:
        recovery = (live - base) / (target - base)
    rec_txt = ("%.0f%%" % (recovery * 100)) if recovery is not None else "不可评估"

    metrics = [
        _metric("活珊瑚覆盖度", live, "%", "优" if cover_score >= .85 else ("良" if cover_score >= .7 else ("中" if cover_score >= .5 else "差")), "kb:gb-indicators", "目标 %.0f%%" % target),
        _metric("恢复率（相对目标）", rec_txt, "", "已计算" if recovery is not None else "缺本底", "kb:gb-recovery-rate", "(现状−本底)/(目标−本底)，下降型指标方向取反"),
        _metric("白化率", bleach, "%", "健康" if bleach < 10 else ("轻度" if bleach < 30 else ("中度" if bleach < 60 else "重度")), "kb:bio-bleach-level", "<10% 健康 / 10–30 轻度 / 30–60 中度 / ≥60 重度"),
        _metric("死亡率", mort, "%", "低" if mort < 5 else ("中" if mort < 15 else "高"), "kb:gb-indicators"),
        _metric("大型藻类覆盖度", algae, "%", "低" if algae < 10 else ("中" if algae < 25 else "高"), "kb:bio-algae", "持续升高应同步禁渔与陆源污染管控"),
        _metric("病害发生率", dis, "%", "低" if dis < 1 else ("中" if dis < 5 else "高"), "kb:bio-disease", "有坏死边界与推进带，区别于均匀褪色"),
        _metric("石珊瑚种类数", spp, "种", "良" if spp >= 28 else "中", "kb:gb-species"),
    ]
    findings = [
        {"text": "三级评估综合得分 %.2f，修复区总体判定为「%s」；最弱指标为「%s」，是本期限制因子。" % (avg, grade["label"], limit), "basis": "kb:gb-three-level"},
        {"text": "恢复率 %s，须结合监测时长与多时相数据判读；单次观测不足以判定修复成效。" % rec_txt, "basis": "kb:gb-effect-grade"},
    ]
    actions = []
    if limit == "大型藻类覆盖度":
        actions.append(_action("短期", "同步考虑禁渔与陆源营养盐输入管控，压制大型藻类竞争。", "kb:bio-algae"))
    if limit == "白化率":
        actions.append(_action("立即", "核查近期热应激（DHW/BAA），加密白化与死亡率的同单元复测。", "kb:crw-dhw"))
    if limit == "病害发生率":
        actions.append(_action("短期", "按白斑/黑带/黄斑病判读要点复核，记录病灶推进带并隔离可疑源。", "kb:bio-disease"))
    if limit == "活珊瑚覆盖度" and recovery is not None and recovery < 0.5:
        actions.append(_action("长期", "分析胁迫因子并调整种苗组成、投放密度与管护强度，进入下一轮监测—评估—调整循环。", "kb:gb-adaptive"))
    actions.append(_action("长期", "维持统一方法、时间窗与调查单元，影像记录设备/距离/光照并做色彩校正，保证期次可比。", "kb:gb-quality-control"))
    return {
        "grade": grade, "headline": "修复区总体「%s」，限制因子：%s" % (grade["label"], limit),
        "metrics": metrics, "findings": findings, "actions": actions,
        "caveats": ["等级为指标级到修复区级的程序化汇总，不替代专家站位复核", "白化率与死亡率须同一调查单元、同一季节重复观测确认"],
        "queries": "珊瑚覆盖率 白化率 死亡率 大型藻类 三级评估 恢复率",
        "scores": scores,
    }


# ---------------------------------------------------------------- 专家 2：热压力预警
def _thermal(i):
    site = i.get("site") or "西沙·永乐环礁"
    lat, lon = SITE_COORD.get(site, SITE_COORD["西沙·永乐环礁"])
    year = int(_num(i.get("year"), 1998))
    if not NL or not hasattr(NL, "archive_year"):
        return {"grade": {"level": 0, "label": "不可用", "color": "muted"},
                "headline": "NOAA 档案模块不可用", "metrics": [],
                "findings": [{"text": "本地 NOAA 档案模块未加载，无法给出热压力判定。", "basis": "noaa-live"}],
                "actions": [], "caveats": ["档案模块缺失"], "queries": "NOAA DHW BAA 白化预警"}
    row = NL.archive_year(lat, lon, year)
    _src_note = "本地 NOAA CRW 档案 climate_index.json"
    _live_meta = None
    if not row and hasattr(NL, "context_for"):
        # 42 年档案尚未覆盖的点位：降级走 NOAA CRW 实时拉取（南海/珊瑚三角区扩展中）
        live = NL.context_for(lat, lon, year)
        if live and live.get("ok"):
            row = {k: live.get(k) for k in ("baa", "baaLabel", "dhwMax", "baaDays",
                                            "hotspotMax", "sstAnomalyMax", "sstMax", "sstMean")
                   if live.get(k) is not None}
            row["peak"] = str(live.get("peakDate") or "")
            _src_note = "NOAA CRW 实时拉取（该点位 42 年档案建设中，稍后自动切换为本地档案）"
            _live_meta = {"dhwMax": _num(row.get("dhwMax")), "year": year}
    if not row:
        return {"grade": {"level": 0, "label": "无数据", "color": "muted"},
                "headline": "%d 年该坐标无有效档案格点" % year, "metrics": [],
                "findings": [{"text": "该点位 42 年档案尚在增量建设中（南海 8 区 + 珊瑚三角区 5 区队列），且 NOAA 实时通道本次未能取回该年份完整序列；档案落盘后将自动具备完整研判与趋势图。", "basis": "kb:crw-coverage"}],
                "actions": [_action("短期", "可先查询西沙·永乐环礁同纬度参考趋势，或稍后重试（档案每 5 年落盘一批）。", "kb:crw-coverage")],
                "caveats": ["该点位档案建设中，暂无该年份绑定数据"], "queries": "NOAA 点位绑定 无数据 档案建设",
                "meta": {"lat": lat, "lon": lon, "year": year, "live": None}}
    _src_caveat = "数据源：" + _src_note

    baa = int(row.get("baa") or 0)
    dhw = _num(row.get("dhwMax"))
    baa_label = row.get("baaLabel") or ""
    grade = {0: {"level": 1, "label": "无热应激", "color": "green"},
             1: {"level": 2, "label": "观察", "color": "green"},
             2: {"level": 2, "label": "白化警告", "color": "blue"},
             3: {"level": 3, "label": "预警1级", "color": "amber"},
             4: {"level": 4, "label": "预警2级", "color": "red"},
             5: {"level": 4, "label": "预警3级以上", "color": "red"}}.get(baa, {"level": 1, "label": baa_label, "color": "muted"})

    metrics = [
        _metric("DHW 最大值", dhw, "°C·周", "≥4 白化风险 / ≥8 严重", "kb:crw-dhw", "近12周超过 MMM+1℃ 的累积热应激"),
        _metric("BAA 等级", "BAA %d" % baa, "", baa_label, "kb:crw-baa", "2023-12 起五级制：0 无 / 1 观察 / 2 警告 / 3 预警1 / 4 预警2 / 5 预警3+"),
        _metric("DHW≥4 天数", row.get("daysDhwGe4", 0), "天", "累积强度", "kb:crw-dhw"),
        _metric("DHW≥8 天数", row.get("daysDhwGe8", 0), "天", "死亡风险", "kb:crw-dhw"),
        _metric("峰值日期", row.get("peakDate", ""), "", "年内峰值", "noaa-live"),
        _metric("序列覆盖", row.get("coverageDays", 0), "天", "不完整年" if int(row.get("coverageDays") or 0) < 300 else "完整年", "kb:crw-partial"),
    ]
    if baa <= 1:
        act = [_action("长期", "维持常规月度监测，记录基线水温与 WhF 参照。", "kb:crw-dhw")]
    elif baa == 2:
        act = [_action("短期", "加密至周度核查，准备白化响应物资与潜水核查排期。", "kb:crw-baa")]
    elif baa == 3:
        act = [_action("立即", "启动白化响应预案：限制旅游与工程扰动，加密现场巡查并采集白化率。", "kb:crw-baa"),
               _action("短期", "按同单元重复观测口径区分白化与死亡，避免短期褪色误判。", "kb:gb-bleach-def")]
    else:
        act = [_action("立即", "启动高级别应急响应：暂停非必要水下作业，标记高风险礁区并上报。", "kb:crw-baa"),
               _action("立即", "复核 HotSpot 与持续周数，评估可逆窗口与死亡风险。", "kb:bio-bleach")]
    findings = [
        {"text": "%s %d 年档案 DHW 峰值 %.2f ℃·周，BAA %d（%s），判定为「%s」。" % (site, year, dhw, baa, baa_label, grade["label"]), "basis": "noaa-live"},
        {"text": "该值为 5 km 格点档案的年度峰值（区域口径），不等同于潜水员实测点位值。", "basis": "kb:crw-coverage"},
    ]
    caveats = ["档案为卫星格点峰值，非点位实测；30–60 km 内视为邻域参考", "短时降温后数周内可恢复，单次观测须结合热应激持续时间", _src_caveat]
    if int(row.get("coverageDays") or 0) < 300:
        caveats.append("当年序列未覆盖满 300 天，标记为不完整年，不得与完整年直接比较")
    return {"grade": grade, "headline": "%d 年 %s：DHW %.2f ℃·周，BAA %d" % (year, grade["label"], dhw, baa),
            "metrics": metrics, "findings": findings, "actions": act, "caveats": caveats,
            "queries": "NOAA DHW BAA 白化预警 热应激 响应", "meta": {"lat": lat, "lon": lon, "year": year, "live": _live_meta}}


# ---------------------------------------------------------------- 专家 3：敌害处置
def _cots(i):
    density = _num(i.get("density"), 6)
    area = _num(i.get("area"), 5)
    stage = i.get("stage") or "成体为主"
    # 真实口径：kb:bio-cots 一只成体每年取食 5–10 m² 珊瑚
    per = 7.5  # 5–10 m² 的中值，用于区间估算
    # 单位换算：1 ha = 10000 m² = 100 个 100m² 样方
    count = density * area * 100
    annual = count * per
    reef_area = area * 10000
    ratio = annual / max(reef_area, 1)
    # 定性等级：基于取食压力相对面积的比例，标注为项目推算口径
    if ratio >= 0.10:
        grade = {"level": 4, "label": "重度压力", "color": "red"}
    elif ratio >= 0.03:
        grade = {"level": 3, "label": "需立即处置", "color": "amber"}
    elif ratio >= 0.005:
        grade = {"level": 2, "label": "需核查", "color": "blue"}
    else:
        grade = {"level": 1, "label": "零星", "color": "green"}
    metrics = [
        _metric("检出密度", density, "只/100m²", "输入参数", "fauna:fauna-acanthaster-planci"),
        _metric("估算个体数", int(count), "只", "密度×面积推算", "kb:bio-cots"),
        _metric("年潜在取食面积", "%d–%d" % (int(count * 5), int(count * 10)), "m²/年", "按 5–10 m²/只·年", "kb:bio-cots", "占受影响礁区约 %.1f%%" % (ratio * 100)),
        _metric("个体阶段", stage, "", "影响清除优先级", "kb:bio-cots"),
    ]
    findings = [
        {"text": "按一只成体每年取食 5–10 m² 珊瑚的公开口径，估算该区域年潜在取食 %.0f–%.0f m²，判定为「%s」。" % (count * 5, count * 10, grade["label"]), "basis": "kb:bio-cots"},
        {"text": "取食压力比例为项目推算口径（非国标分级），用于排序处置优先级，不替代现场种群密度普查。", "basis": "kb:bio-cots"},
        {"text": "长棘海星为珊瑚头号生物敌害，暴发可在数月内使整片礁区珊瑚损失过半；检出应触发核查。", "basis": "kb:bio-cots"},
    ]
    actions = [
        _action("立即", "组织人工徒手清除，采用醋酸注射法；严禁打断分尸，残体可再生繁殖。", "kb:bio-cots"),
        _action("立即", "作业人员佩戴防护，避免棘刺蜇伤；清除个体集中无害化处理。", "fauna:fauna-acanthaster-planci"),
        _action("短期", "清除后按同单元复测密度，纳入监测库跟踪暴发动态。", "kb:mon-transect"),
    ]
    if stage == "幼体为主":
        actions.insert(1, _action("短期", "幼体为主时加密苗圃与移植区巡检，防止隐蔽扩散。", "kb:res-nursery"))
    return {"grade": grade, "headline": "敌害压力「%s」：年潜在取食约 %.0f m²" % (grade["label"], annual),
            "metrics": metrics, "findings": findings, "actions": actions,
            "caveats": ["压力分级为项目推算口径，非国标阈值", "真实取食率受水温、猎物可得性与个体大小影响"],
            "queries": "长棘海星 棘冠海星 敌害 清除 醋酸 珊瑚", "meta": {"density": density, "area": area, "ratio": round(ratio, 4)}}


# ---------------------------------------------------------------- 专家 4：修复方案
def _restore(i):
    substrate = i.get("substrate") or "碎石底"
    heat = i.get("heatHistory") or "中"
    flow = i.get("flow") or "良好"
    goal = i.get("goal") or "提高覆盖率"
    route, species, window = [], [], []
    if substrate in ("碎石底", "坍塌砂底"):
        route.append(("立即", "先做底质稳定化：混凝土礁体或电沉积礁架抗台风浪，避免单纯沉礁无珊瑚自发恢复。", "kb:res-artificial"))
    if substrate == "健康硬底":
        route.append(("短期", "采用苗圃悬挂培育 6–18 个月，断枝长至 10 cm 以上再移植回礁区。", "kb:res-nursery"))
    else:
        route.append(("短期", "底质稳定后开展断枝移植；无性繁殖是苗圃与移植的生物学基础。", "kb:bio-reproduce"))
    if heat == "高":
        species.append(("长期", "优先块状/团块状耐热类群（如滨珊瑚 Porites），提高 Durusdinium 共生比例群体权重。", "kb:bio-resilience"))
    if heat == "低":
        species.append(("长期", "可纳入生长快、栖地结构复杂的分枝状鹿角珊瑚 Acropora，提升立体栖息空间。", "kb:tax-acropora"))
    species.append(("长期", "构建多物种组合、选本地种与遗传多样性高的群体；单一分枝种在热浪中风险更高。", "kb:gb-species"))
    if flow == "滞流":
        window.append(("短期", "滞流区沉积与热应激风险高，优先选水体交换良好、历史白化频率低的微生境。", "kb:bio-restore"))
    else:
        window.append(("短期", "投放避开 6–9 月高温与白化预警期，选水温上升前的窗口。", "kb:bio-restore"))
    metrics = [
        _metric("技术路线", "→".join(["底质稳定" if substrate != "健康硬底" else "健康硬底", "苗圃培育", "断枝移植"]), "", "按底质条件", "kb:res-nursery"),
        _metric("投放时间窗", "避开 6–9 月", "", "水温上升前", "kb:bio-restore"),
        _metric("见效周期", "1–2 年附着 / 3–5 年成群 / 10 年繁殖功能", "", "多时相评估", "kb:res-scale"),
        _metric("种苗合规", "石珊瑚目国家二级", "", "需合法来源", "kb:law-protection"),
    ]
    grade = {"level": 3, "label": "方案已生成", "color": "blue"}
    return {"grade": grade, "headline": "针对「%s」生成修复技术路线（%s优先）" % (substrate, goal),
            "metrics": metrics,
            "findings": [
                {"text": "底质为%s，%s" % (substrate, "需先稳定底质再移植。" if substrate != "健康硬底" else "可直接进入苗圃—移植流程。"), "basis": "kb:res-artificial"},
                {"text": "修复见效以年计：覆盖率自然恢复每年约 1–3 个百分点，一次投放不能立即下结论。", "basis": "kb:res-scale"},
            ],
            "actions": [{"priority": p, "item": t, "basis": b} for p, t, b in route + species + window],
            "caveats": ["种苗须来自合法人工繁育或批准采集来源（CITES 附录 II / 国家二级）", "具体投放密度与站位须依据现场本底调查确定"],
            "queries": "珊瑚修复 苗圃 移植 底质稳定 种苗 时间窗", "meta": {"substrate": substrate, "goal": goal}}


# ---------------------------------------------------------------- 专家 5：物种鉴定
def _species(i):
    morph = i.get("morph") or "分枝状/桌形"
    region = i.get("region") or "西沙"
    color = i.get("color") or "棕褐"
    table = {
        "分枝状/桌形": ("鹿角珊瑚属 Acropora", "生长最快、为鱼类提供立体栖地，但对热压力最敏感，常最先白化", "kb:tax-acropora"),
        "团块状巨大": ("滨珊瑚属 Porites", "生长慢、寿命可达数百年至千年，耐浊度与热压力，礁体骨架主力", "kb:tax-porites"),
        "迷宫状纹路": ("扁脑珊瑚 Platygyra", "迷宫状肋脊纹路，团块状，中等耐热，夜间伸展触手捕食", "kb:tax-brain"),
        "蜂窝状杯体": ("菊珊瑚 Favia/Favites", "多边形蜂窝状珊瑚杯，团块状，中等耐热", "kb:tax-brain"),
        "软体随水摇曳": ("软珊瑚 Sinularia/Sarcophyton", "无坚硬碳酸钙骨骼、不参与造礁，对浊度耐受更高", "kb:tax-soft"),
        "单体大花伴小丑鱼": ("海葵（非珊瑚）", "单体大、不分泌钙质骨骼、不成礁，常与小丑鱼共生", "kb:tax-anemone"),
    }
    name, trait, basis = table.get(morph, table["分枝状/桌形"])
    if region in ("西沙", "南沙", "中沙"):
        prior = "热带环礁，种类丰富、分枝状 Acropora 占比高，对热浪更敏感；热浪多见于 6–9 月"
    elif region == "海南近岸":
        prior = "亚热带边缘礁，冬季低温与夏季热浪交替，以块状 Porites/Favites 为主"
    else:
        prior = "珊瑚金三角，全球最高造礁珊瑚多样性，兼具强厄尔尼诺热浪与局地人类活动压力"
    prot = "石珊瑚目全部种为国家二级保护野生动物；列入 CITES 附录 II" if "海葵" not in name and "软珊瑚" not in name else "软珊瑚按水生动植物管理 / 海葵非石珊瑚目"
    if color == "苍白/白化":
        note = "现场呈苍白：可能为白化（仍有活组织），需结合热应激持续时间判断可逆性，勿与死亡混淆"
        nb = "kb:bio-bleach"
    elif color == "灰绿覆藻":
        note = "灰绿覆藻且骨骼松脆提示死亡后被丝状藻与沉积物覆盖，应与白化区分"
        nb = "kb:bio-color"
    else:
        note = "棕褐主色来自虫黄藻色素；鲜艳荧光色来自珊瑚自身荧光蛋白（防晒与抗氧化）"
        nb = "kb:bio-color"
    grade = {"level": 3, "label": "初判完成", "color": "blue"}
    metrics = [
        _metric("形态初判", name, "", "启发式研判", basis),
        _metric("礁域先验", prior, "", region, "prior:regions"),
        _metric("保护级别", prot, "", "合规提示", "kb:law-china"),
        _metric("颜色判读", note, "", color, nb),
    ]
    return {"grade": grade, "headline": "形态初判：%s（%s）" % (name, region),
            "metrics": metrics,
            "findings": [
                {"text": "%s：%s。" % (name, trait), "basis": basis},
                {"text": "%s 礁域背景：%s。" % (region, prior), "basis": "kb:scs-context" if region != "珊瑚金三角" else "kb:ct-context"},
                {"text": "%s。" % note, "basis": nb},
            ],
            "actions": [
                _action("短期", "以属级结论为先，种级须结合骨骼/显微特征或图像探针复核。", "doc:tech_report:0"),
                _action("长期", "现场作业遵守保护规定，采捕、交易、运输须依法取得许可。", "kb:law-china"),
            ],
            "caveats": ["形态启发式初判，不替代图像探针与显微鉴定", "地理先验只调整属种排序，不改变识别证据本身"]
                       + (["珊瑚三角区属跨海域场景：种级识别泛化精度有限（留一区域 top1 约 21.6%），须以属级结论为先并现场复核"]
                          if region in ("珊瑚三角区", "珊瑚金三角") else []),
            "queries": "珊瑚 鹿角珊瑚 滨珊瑚 脑珊瑚 软珊瑚 海葵 形态 鉴定", "meta": {"morph": morph, "region": region}}


# ---------------------------------------------------------------- 专家 6：监测方案
def _monitor(i):
    goal = i.get("goal") or "修复效果评估"
    scale = _num(i.get("scale"), 5)
    freq = i.get("frequency") or "每年 1 次"
    stations = max(3, min(20, int(scale / 2) + 3))
    methods = [
        ("长期", "主线采用断面样带法：布设 20–50 m 卷尺，线截距法记录底质与种类交点，可重复、可比。", "kb:mon-transect"),
        ("长期", "辅以 1×1 m 照片样方垂直拍摄，离岸随机点判读覆盖率，固定样方与拍摄参数。", "kb:mon-quadrat"),
    ]
    if scale >= 10:
        methods.append(("长期", "大范围增加 eDNA 筛查隐藏种与微型生物，与影像识别互补。", "kb:mon-edna"))
    indicators = ["活珊瑚覆盖度", "造礁石珊瑚种类数", "珊瑚白化率", "珊瑚死亡率", "珊瑚病害发生率", "大型藻类覆盖度", "底质类型", "水质与水文要素"]
    metrics = [
        _metric("建议站位", stations, "个", "按规模 %g ha 估算" % scale, "kb:gb-three-level", "项目建议口径，现场按地形调整"),
        _metric("调查频次", freq, "", "多时相必需", "kb:res-scale"),
        _metric("评估周期", "3–5 年", "", "GB/T 45025 要求", "kb:res-scale"),
        _metric("基本指标", "、".join(indicators[:6]) + " 等", "", "8 类指标", "kb:gb-indicators"),
    ]
    actions = methods + [
        ("立即", "%s：按三级评估先做指标级达标判定，再站位级汇总，最后修复区级加权。" % goal, "kb:gb-three-level"),
        ("短期", "统一方法、时间窗与调查单元；影像记录设备/距离/光照与水质，必要时色彩校正。", "kb:gb-quality-control"),
        ("短期", "水质同步覆盖水温、盐度、pH、溶解氧、营养盐、浊度，做平行样与空白校正。", "kb:hy-monitoring"),
        ("长期", "单期观测不足以判定成效，按 3–5 年多时相复测并计算恢复率。", "kb:gb-effect-grade"),
    ]
    return {"grade": {"level": 3, "label": "方案已生成", "color": "blue"},
            "headline": "%s：建议 %d 个站位，%s" % (goal, stations, freq),
            "metrics": metrics,
            "findings": [
                {"text": "按 GB/T 45025-2024 三级评估设计：指标级→站位级→修复区级，任一关键指标不达标须分析原因。", "basis": "kb:gb-three-level"},
                {"text": "覆盖 %d 类基本指标，必要时增设鱼类与大型底栖生物多样性指标。" % len(indicators), "basis": "kb:gb-indicators"},
            ],
            "actions": [{"priority": p, "item": t, "basis": b} for p, t, b in actions],
            "caveats": ["站位数量为项目建议口径，须按礁区地形与可达性现场调整", "监测时长不足时判为不可评估，不强行分级"],
            "queries": "珊瑚监测 样带 样方 eDNA 指标 质控 三级评估", "meta": {"goal": goal, "scale": scale, "stations": stations}}


# ---------------------------------------------------------------- 专家 0：影像联合研判（多模态 VQA）
def _perceive(i, bundle=None):
    """对标 CoralVQA / 瑶华：图像 → 视觉证据 → 领域推理 → 结构化结论。

    所有数值来自上传影像经视觉工具链抽取的证据（证据包），
    本函数只做确定性汇总与等级映射，不臆造画面里没有的事实。
    """
    q = i.get("question") or "这片礁区整体状况如何"
    region = i.get("region") or "西沙"
    by = (bundle or {}).get("byKey", {})
    items = (bundle or {}).get("items") or []
    if not (bundle or {}).get("available") or not items:
        return {
            "grade": {"level": 0, "label": "待上传影像", "color": "muted"},
            "headline": "尚未获取到影像证据——请先在「AI 识别」上传水下照片，或直接把识别结果的影像证据带入",
            "metrics": [],
            "findings": [{"text": "影像联合研判必须基于真实图像抽取的证据，不能用填报参数代替；这是本专家与参数型专家的根本区别。",
                          "basis": "image-evidence"}],
            "actions": [{"priority": "立即", "item": "在识别页上传清晰的珊瑚礁水下照片，回到本页选择「影像联合研判」。", "basis": "image-evidence"}],
            "caveats": ["无图像证据时不输出任何覆盖度/白化/敌害判定"],
            "queries": "珊瑚 影像 覆盖度 白化 敌害 联合研判",
            "meta": {"evidenceCount": 0},
        }

    # 等级由「最不利的证据维度」决定（生态保育的保守原则）
    level, driver = 1, "证据有限"
    bl = by.get("bleach_level", {})
    bl_idx = int(bl.get("index") or (bl.get("extra") or {}).get("index") or 0)
    ca = by.get("cots_alert", {})
    th = by.get("thermal", {})
    dhw = float(th.get("dhw") or (th.get("extra") or {}).get("dhw") or 0)

    if bl_idx >= 3:
        level, driver = 4, "重度白化"
    elif bl_idx == 2:
        level, driver = 3, "中度白化"
    if ca.get("value"):
        if ca.get("level") in ("high", "outbreak"):
            level, driver = max(level, 4), "敌害暴发"
        elif ca.get("level") == "watch" and level < 3:
            level, driver = 3, "敌害预警"
    if dhw >= 8:
        level, driver = max(level, 4), "极端热应激"
    elif dhw >= 4 and level < 3:
        level, driver = 3, "热应激达白化阈值"

    grade = {1: {"level": 1, "label": "总体稳定", "color": "green"},
             2: {"level": 2, "label": "需关注", "color": "blue"},
             3: {"level": 3, "label": "重点警戒", "color": "amber"},
             4: {"level": 4, "label": "高危", "color": "red"}}[level]

    # ---------- 关注问题差异化：同一份客观证据，不同视角 ----------
    # 铁律：不改客观数值与等级，只改「聚焦的证据子集 / 排序 / 标题 / 行动 / 图表侧重」
    FOCUS = {
        "这片礁区整体状况如何": {"tag": "综合状况", "angle": "礁区整体健康",
            "keep": None, "chart": "画面证据置信度",
            "queries": "珊瑚 影像 覆盖度 白化 敌害 联合研判"},
        "画面里有敌害吗": {"tag": "敌害核查", "angle": "敌害风险",
            "keep": ["cots_alert", "live_cover", "dominant_species"], "chart": "敌害与栖息证据置信度",
            "queries": "棘冠海星 敌害 密度 暴发 应急清除 珊瑚"},
        "珊瑚是否白化、严重吗": {"tag": "白化分级", "angle": "白化程度与热应激",
            "keep": ["bleach_level", "thermal", "live_cover"], "chart": "白化与热应激证据置信度",
            "queries": "珊瑚 白化 分级 DHW BAA 热应激 五级"},
        "该如何处置与修复": {"tag": "处置修复", "angle": "行动与修复路径",
            "keep": None, "chart": "处置依据证据置信度",
            "queries": "珊瑚 修复 处置 样带复核 监测评估 三级 苗圃"},
    }
    fc = FOCUS.get(q, FOCUS["这片礁区整体状况如何"])
    focus_items = [it for it in items if it["key"] in fc["keep"]] if fc["keep"] else list(items)
    if not focus_items:
        focus_items = list(items)

    # 聚焦问题的证据排在最前（决定 findings/图表呈现顺序，不改数值）
    order = {k: idx for idx, k in enumerate(fc["keep"] or [])}
    focus_items = sorted(focus_items, key=lambda x: order.get(x["key"], 99))

    metrics = [{"name": it["name"], "value": it.get("value"),
                "unit": it.get("unit", ""),
                "status": "图像证据" if it.get("source") == "image" else it.get("source", ""),
                "basis": it.get("basis", ""),
                "hint": it.get("caveat", "")} for it in focus_items]

    findings, cited = [], []
    for it in focus_items:
        findings.append({"text": "%s（置信 %d%%）：%s。%s" % (
            it["name"], int((it.get("confidence") or 0) * 100),
            it.get("value"), it.get("caveat") or "可作为研判依据。"),
            "basis": it.get("basis", "image-evidence")})
        cited.append(it.get("basis", ""))

    # 按问题注入一句聚焦解读（依据已算证据，不新增事实）
    focus_lead = {
        "这片礁区整体状况如何": "综合画面证据，主导风险为%s，覆盖/白化/敌害需合并判读。" % driver,
        "画面里有敌害吗": ("画面证据显示敌害%s；密度与暴发等级仍须现场样带核实。" %
                       ("已触发预警" if ca.get("value") else "未见明确敌害征象")),
        "珊瑚是否白化、严重吗": ("白化分级指数 %s，%s；热应激 DHW %s。" %
                          (bl.get("value", "未判定"),
                           "达中度及以上" if bl_idx >= 2 else "未达中度", dhw if dhw else "无实测")),
        "该如何处置与修复": "以下是按证据优先级排序的处置与修复行动，须结合现场条件执行。",
    }.get(q, "")
    if focus_lead:
        findings.insert(0, {"text": focus_lead, "basis": "focus:" + fc["tag"]})

    actions = []
    if bl_idx >= 2:
        actions.append({"priority": "立即", "item": "核查近期 DHW/BAA 与热应激持续时间，按同单元复测白化率，区分可逆褪色与死亡。", "basis": "kb:crw-baa"})
    if ca.get("value"):
        actions.append({"priority": "立即", "item": "现场样带核查棘冠海星密度（只/ha），达 15–30 只/ha 启动应急清除；严禁分尸。", "basis": "kb:bio-cots"})
    lc = by.get("live_cover", {})
    if lc.get("value") is not None and float(lc["value"]) < 30:
        actions.append({"priority": "长期", "item": "活珊瑚覆盖偏低，进入监测—评估—调整循环，按 GB/T 45025-2024 做三年以上多时相复测。", "basis": "kb:gb-three-level"})

    # 按问题重排行动：敌害问题突出清除、白化突出热应激、修复突出长期路径
    if q == "画面里有敌害吗":
        actions.sort(key=lambda a: 0 if "cots" in a["basis"] else 1)
    elif q == "珊瑚是否白化、严重吗":
        actions.sort(key=lambda a: 0 if "crw" in a["basis"] else 1)
    elif q == "该如何处置与修复":
        actions.append({"priority": "短期", "item": "按 GB/T 45025-2024 建立固定样带/样方基线图，记录设备、距离、光照与坐标，保证跨期可比。", "basis": "kb:gb-quality-control"})
        actions.append({"priority": "长期", "item": "若覆盖持续偏低，评估苗圃培育与断枝移植的适宜性，先做小尺度试点再推广。", "basis": "kb:res-nursery"})
    else:
        actions.append({"priority": "短期", "item": "对画面证据按固定样带/样方复核，记录设备、距离、光照与坐标，保证跨期可比。", "basis": "kb:gb-quality-control"})

    # 无证据时的针对性提示（避免四个问题都空）
    if q == "画面里有敌害吗" and not ca.get("value"):
        caveats_extra = ["本次画面未检出明确敌害征象，不等于敌害不存在；仍需样带密度普查"]
    elif q == "珊瑚是否白化、严重吗" and bl_idx == 0:
        caveats_extra = ["本次未判出白化等级，不代表无白化；光照/白平衡会影响颜色判读"]
    else:
        caveats_extra = []

    # ---------- 结论意见：按关注问题给出明确、可执行的意见（基于已算证据，不臆造新数值） ----------
    cov = lc.get("value")
    cov_ok = cov is not None and cov != ""
    cov_txt = ("覆盖 %g%%" % float(cov)) if cov_ok else "覆盖待核实"
    if q == "画面里有敌害吗":
        if ca.get("value"):
            kind = "敌害暴发征象" if ca.get("level") in ("high", "outbreak") else "敌害预警"
            opinion = "敌害核查结论：画面触发%s，建议立即开展样带密度普查，达 15–30 只/ha 启动应急清除、严禁分尸。" % kind
        else:
            opinion = "敌害核查结论：画面未见明确敌害征象，建议按季度开展样带密度普查；单帧阴性不等于无敌害。"
    elif q == "珊瑚是否白化、严重吗":
        if bl_idx >= 2:
            btxt = "重度白化" if bl_idx >= 3 else "中度白化"
            opinion = "白化研判结论：分级指数 %s（%s）、DHW %s 达白化阈值，建议核查 BAA 并同单元复测白化率，区分可逆褪色与死亡。" % (
                bl.get("value", "?"), btxt, dhw if dhw else "待核实")
        else:
            opinion = "白化研判结论：本次未判出中度及以上白化、DHW %s，建议维持热应激监测；光照与白平衡会影响颜色判读，需人工复核。" % (
                dhw if dhw else "无实测")
    elif q == "该如何处置与修复":
        first = "立即核查热应激(BAA/DHW)与敌害密度" if (bl_idx >= 2 or dhw >= 4 or ca.get("value")) else "维持季度监测并复核固定样方"
        second = "按 GB/T 45025-2024 建立固定样带基线（设备/距离/光照/坐标留档）"
        third = ("%s 偏低，评估苗圃培育与断枝移植小尺度试点" % cov_txt) if (cov_ok and float(cov) < 30) else "覆盖尚可，维持监测—评估—调整循环"
        opinion = "修复建议：%s；%s；%s。（当前主导风险：%s）" % (first, second, third, driver)
    else:
        advice = "维持季度监测并关注热应激累积" if level <= 2 else "重点核查%s并缩短复测间隔" % driver
        opinion = "综合研判结论：礁区%s，主导风险%s、%s；建议%s。" % (grade["label"], driver, cov_txt, advice)

    return {
        "grade": grade,
        "headline": opinion,
        "opinion": opinion,
        "metrics": metrics, "findings": findings, "actions": actions,
        "caveats": [
            "仅基于本张影像抽取的证据；单帧不能替代样带普查与多时相监测",
            "图像覆盖度/白化/属种为轻量视觉模型估计，须人工复核；种级判定需形态或显微证据",
            "区域状态（暴发、退化趋势）需密度普查与历史监测支撑，不由单张照片推断",
        ] + caveats_extra,
        "queries": fc["queries"],
        "meta": {"evidenceCount": len(focus_items), "driver": driver, "region": region,
                 "question": q, "focus": fc["tag"], "chartTitle": fc["chart"],
                 "annotatedUrl": (bundle or {}).get("imageMeta", {}).get("annotatedUrl", "")},
        "evidence": focus_items,
    }


COMPUTERS = {"perceive": lambda i: _perceive(i), "health": _health, "thermal": _thermal, "cots": _cots,
             "restore": _restore, "species": _species, "monitor": _monitor}


def flows():
    return [{"id": f["id"], "name": f["name"], "icon": f["icon"],
             "desc": f["desc"], "basis": f["basis"], "fields": f["fields"]} for f in FLOWS]


def _sources(query: str, limit: int = 5, cited: list[str] | None = None):
    """检索证据 + 把结论中显式引用的依据 ID 精确补入，保证溯源链闭合。"""
    seen, out = set(), []
    for h in retrieve.search(query, k=limit):
        if h["id"] in seen:
            continue
        seen.add(h["id"])
        out.append({"id": h["id"], "title": h["title"], "source": h["source"],
                    "score": round(h.get("score", 0), 3)})
    for bid in (cited or []):
        if bid in seen or not bid:
            continue
        hit = retrieve.by_id(bid)
        if hit:
            seen.add(bid)
            out.append({"id": hit["id"], "title": hit["title"], "source": hit["source"],
                        "score": 1.0, "exact": True})
    return out


def _polish(flow_name: str, payload: dict) -> str:
    """可选 LLM 润色：只组织已判定事实的语言，不改数值与等级。失败返回空串。"""
    if engine._pick_backend() != "api":
        return ""
    facts = payload["headline"] + "\n" + "\n".join(
        "- %s【%s】" % (f["text"], f["basis"]) for f in payload["findings"])
    msgs = [{"role": "system", "content": "你是珊瑚礁保育技术秘书。只把给定研判事实改写为一段连贯、专业、克制的技术说明，不新增任何事实、数值或等级，不改变出处。输出纯文本，200 字以内。"},
            {"role": "user", "content": "专家：%s\n研判：%s" % (flow_name, facts)}]
    body = json.dumps({"model": C.LLM_MODEL, "messages": msgs,
                       "temperature": 0.2, "max_tokens": 400}).encode("utf-8")
    req = urllib.request.Request(C.LLM_BASE.rstrip("/") + "/chat/completions", data=body,
                                 headers={"Authorization": "Bearer " + C.LLM_KEY,
                                          "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=min(C.LLM_TIMEOUT, 12)) as r:
            obj = json.loads(r.read().decode("utf-8"))
        return (obj.get("choices") or [{}])[0].get("message", {}).get("content", "").strip()
    except Exception:
        return ""


def _methodology(flow_id: str, multimodal: bool, has_ai: bool) -> dict:
    """科研架构方法学说明：把模型如何得出结论显性化（对齐科研院所大模型范式）。"""
    return {
        "paradigm": "通用认知底座 + 垂直领域引擎（LLM 组织语言，领域结论由知识底座与确定性规则裁决）",
        "pipeline": [
            {"step": "感知", "desc": "影像经视觉探针抽取结构化证据；手填参数优先，单图不回填区域密度"},
            {"step": "证据总线", "desc": "每项含 value/confidence/source/basis/caveat，运行时溯源可查"},
            {"step": "领域推理", "desc": "阈值/分级/恢复率按 GB/T 45025、NOAA CRW、图鉴纯函数裁决"},
            {"step": "综合研判", "desc": "LLM 只做跨指标关联，不改数值与等级，不确定写需现场核实"},
            {"step": "可视化", "desc": "科研图叠加当年实测与 42 年历史，标注数据口径与 AI 参与"},
        ],
        "multimodal": multimodal,
        "aiSynthesis": has_ai,
        "ruleFirst": True,
        "falsifiable": True,
        "boundary": "结论为卫星格点/影像证据的科研参考，非现场实测；专业机构可二次复核",
    }


def _ai_insight(flow_name: str, payload: dict) -> dict | None:
    """大模型综合研判：只基于已算事实做跨指标解读，不改动数值、等级与出处。"""
    if engine._pick_backend() != "api" or not C.LLM_KEY:
        return None
    meta = payload.get("meta") or {}
    facts = {
        "专家": flow_name, "结论": payload.get("headline"),
        "关注问题": meta.get("question") or "", "研判视角": meta.get("focus") or "",
        "等级": (payload.get("grade") or {}).get("label"),
        "指标": [{"名称": m.get("name"), "值": m.get("value"), "单位": m.get("unit"),
                  "判据": m.get("status")} for m in payload.get("metrics", [])][:8],
        "发现": [f.get("text") for f in payload.get("findings", [])][:6],
        "建议": [{"优先级": a.get("priority"), "事项": a.get("item")}
                 for a in payload.get("actions", [])][:5],
        "边界": payload.get("caveats", [])[:4],
    }
    msgs = [
        {"role": "system", "content":
         "你是珊瑚礁保育大模型的高级研判员，遵循科研范式：只依据给定结构化事实做综合解读，"
         "不得新增任何数值、等级或出处；阈值/分级由确定性规则算出，你只做跨指标关联，且每条关联须可从事实推出、"
         "可被证伪，不确定写「需现场核实」。关注当年实测与历史趋势的关系、限制因子与协同风险。"
         "必须围绕给定「关注问题/研判视角」组织研判，突出该问题关心的证据与结论，不要泛泛而谈。"
         "输出严格 JSON，不要代码块："
         '{"summary":"一句话综合研判","points":["关键关联或风险1","关键关联或风险2"],'
         '"priority":"最优先行动及理由","review":"必须人工复核的点"}'},
        {"role": "user", "content": json.dumps(facts, ensure_ascii=False)}]
    body = json.dumps({"model": C.LLM_MODEL, "messages": msgs,
                       "temperature": 0.25, "max_tokens": 700}).encode("utf-8")
    req = urllib.request.Request(C.LLM_BASE.rstrip("/") + "/chat/completions", data=body,
                                 headers={"Authorization": "Bearer " + C.LLM_KEY,
                                          "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=min(C.LLM_TIMEOUT, 15)) as r:
            obj = json.loads(r.read().decode("utf-8"))
        txt = (obj.get("choices") or [{}])[0].get("message", {}).get("content", "").strip()
        txt = txt.strip("`").removeprefix("json").strip()
        d = json.loads(txt)
        if not isinstance(d, dict) or not d.get("summary"):
            return None
        return {"summary": str(d["summary"])[:220],
                "points": [str(x)[:140] for x in (d.get("points") or [])[:3]],
                "priority": str(d.get("priority") or "")[:180],
                "review": str(d.get("review") or "")[:180]}
    except Exception:
        return None


def run(flow_id: str, inputs: dict, polish: bool = True,
        analysis: dict | None = None, evidence_bundle: dict | None = None) -> dict:
    """运行专家研判。

    analysis / evidence_bundle：可选的多模态证据来源。
      · analysis      = /analyze 的原始 body，本函数内部转成证据包；
      · evidence_bundle = 已规范化的证据包（前端/网关可预先生成）。
    图像证据会回填到语义对应的输入字段（用户手填优先），并在输出中标注来源。
    """
    t0 = time.time()
    flow = FLOW_MAP.get(flow_id)
    if not flow:
        return {"ok": False, "error": "未知工作流：%s" % flow_id, "available": list(FLOW_MAP)}
    inputs = dict(inputs or {})

    # ---- 多模态证据注入 ----
    bundle = evidence_bundle
    if not bundle and analysis:
        bundle = EV.from_analysis(analysis)
    provenance, used = {}, []
    if bundle and bundle.get("available"):
        inputs, provenance = EV.infer_inputs(bundle, flow_id, inputs)
        used = EV.used_evidence(bundle, flow_id)

    if flow_id == "perceive":
        payload = _perceive(inputs, bundle)
    else:
        payload = COMPUTERS[flow_id](inputs)
    cited = [x["basis"] for x in payload["findings"]] + [x["basis"] for x in payload["actions"]]
    # metrics 的 basis 也纳入溯源
    cited += [m["basis"] for m in payload["metrics"] if m.get("basis")]
    srcs = _sources(payload["queries"], 5, cited=cited)
    # 运行期数据源（如 NOAA 档案直查）不在静态索引里，显式补入溯源，避免断链
    if "noaa-live" in cited and not any(s["id"] == "noaa-live" for s in srcs):
        meta = payload.get("meta") or {}
        srcs.append({"id": "noaa-live", "title": "NOAA CRW 42 年逐格点档案（%s 年）" % meta.get("year", ""),
                     "source": "本地 NOAA CRW 档案 climate_index.json", "score": 1.0,
                     "exact": True, "runtime": True})
    narrative = _polish(flow["name"], payload) if polish else ""
    # AI 综合研判 + 双图表层（主图 + 类型错开的辅图），均只重组已判定事实
    insight = _ai_insight(flow["name"], payload) if polish else None
    chart = CH.build(flow_id, inputs, payload, bundle)
    chart2 = CH.build_secondary(flow_id, inputs, payload, chart)
    # 图像证据补入溯源（视觉探针不是静态索引条目，运行时显式登记）
    for it in used:
        p = it.get("probe", "")
        if p and not any(s["id"] == p for s in srcs):
            srcs.append({"id": p, "title": "%s（图像证据）" % it["name"],
                         "source": "视觉探针 · %s" % it.get("basis", ""),
                         "score": it.get("confidence", 0), "exact": True, "runtime": True})

    return {
        "ok": True, "flow": flow_id, "expert": flow["name"],
        "model": C.MODEL_NAME, "version": C.VERSION,
        "grade": payload["grade"], "headline": payload["headline"],
        "metrics": payload["metrics"], "findings": payload["findings"],
        "actions": payload["actions"], "caveats": payload["caveats"],
        "sources": srcs, "narrative": narrative, "aiInsight": insight,
        "chart": chart, "chart2": chart2,
        "methodology": _methodology(flow_id, bool(bundle and bundle.get("available")), bool(insight)),
        "meta": payload.get("meta", {}),
        "evidence": payload.get("evidence") or used,
        "inputProvenance": provenance,
        "multimodal": bool(bundle and bundle.get("available")),
        "latencyMs": int((time.time() - t0) * 1000),
    }


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("flow", choices=list(FLOW_MAP))
    ap.add_argument("--no-polish", action="store_true")
    a = ap.parse_args()
    demo = {f["id"]: {x["key"]: x.get("default") for x in f["fields"]} for f in FLOWS}
    print(json.dumps(run(a.flow, demo[a.flow], polish=not a.no_polish), ensure_ascii=False, indent=2))
