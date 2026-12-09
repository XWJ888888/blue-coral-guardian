#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
reef_regions.py —— 珊瑚礁监测点位库 + 区域热压力（往年）检索
================================================================
为什么要有这个模块
------------------
旧版的 NOAA 数据只覆盖「仙本那 0.1°×0.1°」一个格网（见 climate_context.py 的
GRID_MARGIN_DEG 覆盖闸门）。也就是说，除了那个小格子，任何经纬度都拿不到
热压力/修复优先级结论 —— 手机在南海拍一张照片，坐标是西沙，系统只能说
"不在覆盖范围内"。

本模块把覆盖范围扩到**南海 + 珊瑚金三角（Coral Triangle）**为主体，另加若干
印太对照礁区，并给每个点位绑定：区域、国别、礁型、代表种、数据源格点。

三个能力
--------
1. `SITES`：点位注册表（经纬度、区域、国别、礁型、深度带、代表种）。
2. `match_point(lat, lon)`：任意坐标 → 最近点位，带**距离闸门**：
      ≤ 60 km   → bound（可做区域预测与优先级）
      60~150 km → neighbourhood（邻域参考，明确标注"非本点位实测"）
      > 150 km  → unbound（不编结论，只报最近点位与距离）
3. `regional_history(site_id)` / `forecast(site_id, year)`：读缓存的 NOAA CRW
   逐日 DHW / BAA 年聚合表，输出往年序列、白化年频次、重现期、当年状态与
   投放时间窗建议。数据由 `fetch_noaa_regions.py` 预抓，离线可用。

数据口径
--------
NOAA CRW 5km 卫星产品（`NOAA_DHW` / `dhw_5km`）：
  · CRW_DHW  —— 白化热应激累积（°C-weeks），≥4 触发白化、≥8 严重白化+死亡风险
  · CRW_BAA  —— Bleaching Alert Area（0 无 / 1 观察 / 2 警告 / 3 2级 / 4 3级 / 5 4级）
年聚合字段：dhwMax, daysDhw4, daysDhw8, baaMax, baaDays(各级天数), coverageDays
"""
from __future__ import annotations

import json
import math
import os
from datetime import date, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent          # CODE/
DATA = ROOT / "data" / "noaa_regions"
INDEX = DATA / "index.json"

# ---------------------------------------------------------------- 点位注册表
# 经纬度取礁区中心附近；lat/lon 精确到 0.01°（5km 产品格点约 0.05°）
SITES: list[dict[str, Any]] = [
    # ---------------- 南海（主体，优先补齐）----------------
    {"id": "scs_xisha_yongxing", "nameCn": "西沙·永兴岛", "nameEn": "Xisha - Woody Island",
     "region": "南海", "subRegion": "西沙群岛", "country": "中国", "lat": 16.834, "lon": 112.338,
     "reefType": "环礁礁坪", "depthBand": "0-15 m",
     "keySpecies": ["Acropora digitifera", "Porites lutea", "Montipora digitata", "Favites abdita"]},
    {"id": "scs_xisha_qilianyu", "nameCn": "西沙·七连屿", "nameEn": "Xisha - Qilianyu",
     "region": "南海", "subRegion": "西沙群岛", "country": "中国", "lat": 16.955, "lon": 112.285,
     "reefType": "环礁礁坪", "depthBand": "0-12 m",
     "keySpecies": ["Acropora humilis", "Pocillopora damicornis", "Porites lobata"]},
    {"id": "scs_xisha_yongle", "nameCn": "西沙·永乐环礁", "nameEn": "Xisha - Yongle Atoll",
     "region": "南海", "subRegion": "西沙群岛", "country": "中国", "lat": 16.520, "lon": 111.680,
     "reefType": "环礁潟湖", "depthBand": "1-20 m",
     "keySpecies": ["Acropora formosa", "Porites cylindrica", "Goniopora lobata"]},
    {"id": "scs_zhongsha_huangyan", "nameCn": "中沙·黄岩岛", "nameEn": "Zhongsha - Scarborough Shoal",
     "region": "南海", "subRegion": "中沙群岛", "country": "中国", "lat": 15.150, "lon": 117.750,
     "reefType": "环礁", "depthBand": "0-20 m",
     "keySpecies": ["Acropora spp.", "Porites lutea", "Millepora spp."]},
    {"id": "scs_nansha_yongshu", "nameCn": "南沙·永暑礁", "nameEn": "Nansha - Fiery Cross Reef",
     "region": "南海", "subRegion": "南沙群岛", "country": "中国", "lat": 9.550, "lon": 112.890,
     "reefType": "环礁", "depthBand": "0-25 m",
     "keySpecies": ["Acropora digitifera", "Montipora aequituberculata", "Porites lobata"]},
    {"id": "scs_nansha_zhubi", "nameCn": "南沙·渚碧礁", "nameEn": "Nansha - Subi Reef",
     "region": "南海", "subRegion": "南沙群岛", "country": "中国", "lat": 10.920, "lon": 114.070,
     "reefType": "环礁", "depthBand": "0-20 m",
     "keySpecies": ["Acropora millepora", "Pocillopora damicornis", "Favites abdita"]},
    {"id": "scs_nansha_meiji", "nameCn": "南沙·美济礁", "nameEn": "Nansha - Mischief Reef",
     "region": "南海", "subRegion": "南沙群岛", "country": "中国", "lat": 9.900, "lon": 115.530,
     "reefType": "环礁潟湖", "depthBand": "1-25 m",
     "keySpecies": ["Acropora formosa", "Porites cylindrica", "Euphyllia ancora"]},
    {"id": "scs_nansha_taiping", "nameCn": "南沙·太平岛", "nameEn": "Nansha - Itu Aba",
     "region": "南海", "subRegion": "南沙群岛", "country": "中国", "lat": 10.377, "lon": 114.365,
     "reefType": "环礁礁坪", "depthBand": "0-15 m",
     "keySpecies": ["Acropora humilis", "Porites lutea", "Goniastrea retiformis"]},
    {"id": "scs_dongsha_pratas", "nameCn": "东沙·东沙岛", "nameEn": "Dongsha - Pratas",
     "region": "南海", "subRegion": "东沙群岛", "country": "中国", "lat": 20.700, "lon": 116.720,
     "reefType": "环礁", "depthBand": "0-20 m",
     "keySpecies": ["Acropora spp.", "Porites lobata", "Millepora spp."]},
    {"id": "scs_hainan_sanya", "nameCn": "海南·三亚鹿回头", "nameEn": "Hainan - Sanya Luhuitou",
     "region": "南海", "subRegion": "海南岛", "country": "中国", "lat": 18.210, "lon": 109.500,
     "reefType": "岸礁", "depthBand": "1-12 m",
     "keySpecies": ["Porites lutea", "Favites abdita", "Goniastrea aspera", "Acropora pruinosa"]},
    {"id": "scs_hainan_linghsui", "nameCn": "海南·陵水分界洲", "nameEn": "Hainan - Lingshui Fenjiezhou",
     "region": "南海", "subRegion": "海南岛", "country": "中国", "lat": 18.570, "lon": 110.200,
     "reefType": "岸礁", "depthBand": "2-15 m",
     "keySpecies": ["Porites lutea", "Montipora digitata", "Favites pentagona"]},
    {"id": "scs_hainan_wenchang", "nameCn": "海南·文昌铜鼓岭", "nameEn": "Hainan - Wenchang Tongguling",
     "region": "南海", "subRegion": "海南岛", "country": "中国", "lat": 19.600, "lon": 111.030,
     "reefType": "岸礁", "depthBand": "2-15 m",
     "keySpecies": ["Porites lutea", "Acropora pruinosa", "Favites abdita"]},
    {"id": "scs_weizhou", "nameCn": "北部湾·涠洲岛", "nameEn": "Beibu Gulf - Weizhou Island",
     "region": "南海", "subRegion": "北部湾", "country": "中国", "lat": 21.030, "lon": 109.120,
     "reefType": "火山岛岸礁", "depthBand": "1-15 m",
     "keySpecies": ["Porites lutea", "Favites abdita", "Goniastrea aspera"]},
    {"id": "scs_dayawan", "nameCn": "大亚湾·大鹏半岛", "nameEn": "Daya Bay - Dapeng",
     "region": "南海", "subRegion": "粤东", "country": "中国", "lat": 22.550, "lon": 114.550,
     "reefType": "亚热带岸礁", "depthBand": "1-10 m",
     "keySpecies": ["Porites lutea", "Favites abdita", "Tubastraea spp."]},
    {"id": "scs_dongshan", "nameCn": "东山岛·珊瑚保护区", "nameEn": "Dongshan Island",
     "region": "南海", "subRegion": "闽南", "country": "中国", "lat": 23.700, "lon": 117.500,
     "reefType": "亚热带岸礁", "depthBand": "1-8 m",
     "keySpecies": ["Porites lutea", "Favites abdita"]},
    {"id": "scs_penghu", "nameCn": "澎湖·望安", "nameEn": "Penghu - Wangan",
     "region": "南海", "subRegion": "台湾海峡", "country": "中国", "lat": 23.550, "lon": 119.600,
     "reefType": "玄武岩岸礁", "depthBand": "1-10 m",
     "keySpecies": ["Porites lutea", "Acropora spp.", "Goniastrea aspera"]},
    {"id": "scs_kenting", "nameCn": "垦丁·后壁湖", "nameEn": "Kenting - Houbihu",
     "region": "南海", "subRegion": "台湾南部", "country": "中国", "lat": 21.945, "lon": 120.745,
     "reefType": "裙礁", "depthBand": "1-15 m",
     "keySpecies": ["Acropora humilis", "Porites lutea", "Pocillopora damicornis"]},
    {"id": "scs_nhatrang", "nameCn": "越南·芽庄", "nameEn": "Vietnam - Nha Trang",
     "region": "南海", "subRegion": "越南中南部", "country": "越南", "lat": 12.200, "lon": 109.300,
     "reefType": "岸礁", "depthBand": "2-18 m",
     "keySpecies": ["Acropora formosa", "Porites lutea", "Montipora digitata"]},

    # ---------------- 珊瑚金三角（第二优先）----------------
    {"id": "ct_semporna", "nameCn": "马来西亚·仙本那", "nameEn": "Malaysia - Semporna",
     "region": "珊瑚金三角", "subRegion": "沙巴", "country": "马来西亚", "lat": 4.400, "lon": 118.800,
     "reefType": "珊瑚礁群", "depthBand": "2-25 m",
     "keySpecies": ["Acropora digitifera", "Montipora digitata", "Porites lobata", "Pocillopora damicornis"]},
    {"id": "ct_palawan_puerto", "nameCn": "菲律宾·巴拉望(公主港)", "nameEn": "Philippines - Palawan Puerto Princesa",
     "region": "珊瑚金三角", "subRegion": "巴拉望", "country": "菲律宾", "lat": 9.750, "lon": 118.750,
     "reefType": "岸礁/岛礁", "depthBand": "2-25 m",
     "keySpecies": ["Acropora formosa", "Porites cylindrica", "Fungia fungites"]},
    {"id": "ct_tubbataha", "nameCn": "菲律宾·图巴塔哈", "nameEn": "Philippines - Tubbataha",
     "region": "珊瑚金三角", "subRegion": "苏禄海", "country": "菲律宾", "lat": 8.900, "lon": 119.900,
     "reefType": "环礁", "depthBand": "1-30 m",
     "keySpecies": ["Acropora spp.", "Porites lobata", "Millepora spp."]},
    {"id": "ct_apo_reef", "nameCn": "菲律宾·阿波礁", "nameEn": "Philippines - Apo Reef",
     "region": "珊瑚金三角", "subRegion": "民都洛", "country": "菲律宾", "lat": 12.650, "lon": 120.450,
     "reefType": "环礁", "depthBand": "2-25 m",
     "keySpecies": ["Acropora digitifera", "Porites lutea", "Pocillopora damicornis"]},
    {"id": "ct_raja_ampat", "nameCn": "印尼·四王群岛", "nameEn": "Indonesia - Raja Ampat",
     "region": "珊瑚金三角", "subRegion": "西巴布亚", "country": "印尼", "lat": 0.550, "lon": 130.200,
     "reefType": "岩礁/海峡礁", "depthBand": "1-30 m",
     "keySpecies": ["Acropora formosa", "Seriatopora hystrix", "Porites cylindrica"]},
    {"id": "ct_komodo", "nameCn": "印尼·科莫多", "nameEn": "Indonesia - Komodo",
     "region": "珊瑚金三角", "subRegion": "东努沙登加拉", "country": "印尼", "lat": -8.550, "lon": 119.500,
     "reefType": "火山岩礁", "depthBand": "1-25 m",
     "keySpecies": ["Acropora humilis", "Porites lobata", "Tubastraea spp."]},
    {"id": "ct_bunaken", "nameCn": "印尼·美娜多布纳肯", "nameEn": "Indonesia - Bunaken",
     "region": "珊瑚金三角", "subRegion": "北苏拉威西", "country": "印尼", "lat": 1.620, "lon": 124.750,
     "reefType": "断崖礁", "depthBand": "1-30 m",
     "keySpecies": ["Acropora formosa", "Seriatopora hystrix", "Euphyllia ancora"]},
    {"id": "ct_wakatobi", "nameCn": "印尼·瓦卡托比", "nameEn": "Indonesia - Wakatobi",
     "region": "珊瑚金三角", "subRegion": "东南苏拉威西", "country": "印尼", "lat": -5.350, "lon": 123.550,
     "reefType": "裙礁", "depthBand": "1-25 m",
     "keySpecies": ["Acropora digitifera", "Porites cylindrica", "Fungia fungites"]},
    {"id": "ct_bali_tulamben", "nameCn": "印尼·巴厘岛图兰奔", "nameEn": "Indonesia - Bali Tulamben",
     "region": "珊瑚金三角", "subRegion": "巴厘", "country": "印尼", "lat": -8.270, "lon": 115.590,
     "reefType": "火山岸礁", "depthBand": "3-25 m",
     "keySpecies": ["Acropora spp.", "Porites lutea", "Tubastraea spp."]},
    {"id": "ct_seribu", "nameCn": "印尼·雅加达千岛", "nameEn": "Indonesia - Kepulauan Seribu",
     "region": "珊瑚金三角", "subRegion": "爪哇海", "country": "印尼", "lat": -5.600, "lon": 106.580,
     "reefType": "近岸岛礁", "depthBand": "2-15 m",
     "keySpecies": ["Porites lutea", "Montipora digitata", "Favites abdita"]},
    {"id": "ct_redang", "nameCn": "马来西亚·热浪岛", "nameEn": "Malaysia - Redang",
     "region": "珊瑚金三角", "subRegion": "登嘉楼", "country": "马来西亚", "lat": 5.780, "lon": 103.020,
     "reefType": "岛礁", "depthBand": "2-20 m",
     "keySpecies": ["Acropora formosa", "Porites lutea", "Pocillopora damicornis"]},
    {"id": "ct_atauro", "nameCn": "东帝汶·阿陶罗", "nameEn": "Timor-Leste - Atauro",
     "region": "珊瑚金三角", "subRegion": "帝汶", "country": "东帝汶", "lat": -8.230, "lon": 125.580,
     "reefType": "断崖礁", "depthBand": "2-30 m",
     "keySpecies": ["Acropora spp.", "Porites cylindrica", "Fungia fungites"]},
    {"id": "ct_marovo", "nameCn": "所罗门·马罗沃", "nameEn": "Solomon Islands - Marovo",
     "region": "珊瑚金三角", "subRegion": "西省", "country": "所罗门群岛", "lat": -8.450, "lon": 158.100,
     "reefType": "潟湖礁", "depthBand": "1-25 m",
     "keySpecies": ["Acropora formosa", "Porites cylindrica", "Seriatopora hystrix"]},
    {"id": "ct_kimbe", "nameCn": "巴新·金贝湾", "nameEn": "PNG - Kimbe Bay",
     "region": "珊瑚金三角", "subRegion": "西新不列颠", "country": "巴布亚新几内亚", "lat": -5.550, "lon": 150.150,
     "reefType": "火山岛礁", "depthBand": "1-30 m",
     "keySpecies": ["Acropora spp.", "Porites lobata", "Millepora spp."]},
    {"id": "ct_madang", "nameCn": "巴新·马当", "nameEn": "PNG - Madang",
     "region": "珊瑚金三角", "subRegion": "马当", "country": "巴布亚新几内亚", "lat": -5.220, "lon": 145.800,
     "reefType": "岸礁", "depthBand": "1-20 m",
     "keySpecies": ["Acropora formosa", "Porites lutea", "Favites abdita"]},

    # ---------------- 其他印太（对照/泛化，非本地重点）----------------
    {"id": "ip_gbr_heron", "nameCn": "大堡礁·heron 岛", "nameEn": "GBR - Heron Island",
     "region": "其他印太", "subRegion": "大堡礁", "country": "澳大利亚", "lat": -23.450, "lon": 151.920,
     "reefType": "台礁", "depthBand": "1-25 m",
     "keySpecies": ["Acropora formosa", "Porites lobata", "Pocillopora damicornis"]},
    {"id": "ip_gbr_lizard", "nameCn": "大堡礁·蜥蜴岛", "nameEn": "GBR - Lizard Island",
     "region": "其他印太", "subRegion": "大堡礁", "country": "澳大利亚", "lat": -14.670, "lon": 145.450,
     "reefType": "陆架礁", "depthBand": "1-25 m",
     "keySpecies": ["Acropora millepora", "Acropora hyacinthus", "Porites lobata"]},
    {"id": "ip_okinawa_kerama", "nameCn": "冲绳·庆良间", "nameEn": "Japan - Kerama",
     "region": "其他印太", "subRegion": "琉球", "country": "日本", "lat": 26.200, "lon": 127.350,
     "reefType": "裙礁", "depthBand": "2-30 m",
     "keySpecies": ["Acropora digitifera", "Porites lutea", "Montipora digitata"]},
    {"id": "ip_maldives", "nameCn": "马尔代夫·北马累", "nameEn": "Maldives - North Male",
     "region": "其他印太", "subRegion": "马尔代夫", "country": "马尔代夫", "lat": 4.200, "lon": 73.500,
     "reefType": "环礁", "depthBand": "1-25 m",
     "keySpecies": ["Acropora formosa", "Porites lobata", "Pocillopora damicornis"]},
    {"id": "ip_redsea_hurghada", "nameCn": "红海·赫尔格达", "nameEn": "Red Sea - Hurghada",
     "region": "其他印太", "subRegion": "红海", "country": "埃及", "lat": 27.250, "lon": 33.850,
     "reefType": "裙礁", "depthBand": "1-30 m",
     "keySpecies": ["Acropora hemprichii", "Porites lobata", "Millepora dichotoma"]},
    {"id": "ip_thailand_similan", "nameCn": "泰国·斯米兰", "nameEn": "Thailand - Similan",
     "region": "其他印太", "subRegion": "安达曼海", "country": "泰国", "lat": 8.650, "lon": 97.650,
     "reefType": "花岗岩礁", "depthBand": "5-30 m",
     "keySpecies": ["Acropora formosa", "Porites lutea", "Fungia fungites"]},

    # ---------------- 全球对照（加勒比海 / 东太平洋 / 南太平洋 / 西印度洋 / 红海 / 波斯湾）----------------
    {"id": "cb_florida_keys", "nameCn": "加勒比·佛罗里达礁群", "nameEn": "Caribbean - Florida Keys",
     "region": "加勒比海", "subRegion": "佛罗里达", "country": "美国", "lat": 24.55, "lon": -81.80,
     "reefType": "堡礁岸礁", "depthBand": "1-20 m",
     "keySpecies": ["Acropora cervicornis", "Orbicella annularis", "Porites astreoides"]},
    {"id": "cb_belize_barrier", "nameCn": "加勒比·伯利兹堡礁", "nameEn": "Caribbean - Belize Barrier Reef",
     "region": "加勒比海", "subRegion": "伯利兹", "country": "伯利兹", "lat": 16.85, "lon": -88.05,
     "reefType": "堡礁", "depthBand": "1-25 m",
     "keySpecies": ["Acropora cervicornis", "Orbicella franksi", "Agaricia tenuifolia"]},
    {"id": "cb_curacao", "nameCn": "加勒比·库拉索", "nameEn": "Caribbean - Curaçao",
     "region": "加勒比海", "subRegion": "背风群岛", "country": "库拉索", "lat": 12.12, "lon": -68.96,
     "reefType": "断崖礁", "depthBand": "2-30 m",
     "keySpecies": ["Orbicella annularis", "Acropora palmata", "Diploria labyrinthiformis"]},
    {"id": "cb_parguera", "nameCn": "加勒比·波多黎各帕尔格拉", "nameEn": "Caribbean - La Parguera",
     "region": "加勒比海", "subRegion": "波多黎各", "country": "美国", "lat": 17.94, "lon": -67.05,
     "reefType": "岸礁/环礁", "depthBand": "1-25 m",
     "keySpecies": ["Orbicella annularis", "Acropora cervicornis", "Porites porites"]},
    {"id": "ep_galapagos", "nameCn": "东太平洋·加拉帕戈斯", "nameEn": "East Pacific - Galápagos",
     "region": "东太平洋", "subRegion": "加拉帕戈斯", "country": "厄瓜多尔", "lat": -0.60, "lon": -90.40,
     "reefType": "火山岩礁", "depthBand": "2-30 m",
     "keySpecies": ["Pocillopora eydouxi", "Porites lobata", "Gardineroseris planulata"]},
    {"id": "ep_cocos_cr", "nameCn": "东太平洋·科科斯岛", "nameEn": "East Pacific - Cocos Island",
     "region": "东太平洋", "subRegion": "科科斯", "country": "哥斯达黎加", "lat": 5.53, "lon": -87.06,
     "reefType": "火山岩礁", "depthBand": "2-30 m",
     "keySpecies": ["Pocillopora elegans", "Porites lobata", "Pavona clavus"]},
    {"id": "sp_hawaii_oahu", "nameCn": "南太平洋·夏威夷瓦胡", "nameEn": "Pacific - Oahu Hawaii",
     "region": "南太平洋", "subRegion": "夏威夷", "country": "美国", "lat": 21.45, "lon": -157.80,
     "reefType": "岸礁", "depthBand": "1-15 m",
     "keySpecies": ["Porites compressa", "Montipora capitata", "Pocillopora meandrina"]},
    {"id": "sp_tahiti", "nameCn": "南太平洋·塔希提", "nameEn": "Pacific - Tahiti",
     "region": "南太平洋", "subRegion": "法属波利尼西亚", "country": "法国", "lat": -17.55, "lon": -149.83,
     "reefType": "岸礁/环礁", "depthBand": "1-25 m",
     "keySpecies": ["Acropora cytherea", "Pocillopora verrucosa", "Porites rus"]},
    {"id": "sp_fiji_mamanuca", "nameCn": "南太平洋·斐济玛玛奴卡", "nameEn": "Pacific - Mamanuca Fiji",
     "region": "南太平洋", "subRegion": "斐济", "country": "斐济", "lat": -17.80, "lon": 177.40,
     "reefType": "裙礁/陆架礁", "depthBand": "1-25 m",
     "keySpecies": ["Acropora nasuta", "Pocillopora damicornis", "Porites cylindrica"]},
    {"id": "io_seychelles_mahe", "nameCn": "西印度洋·塞舌尔马埃", "nameEn": "W Indian Ocean - Mahe Seychelles",
     "region": "西印度洋", "subRegion": "塞舌尔", "country": "塞舌尔", "lat": -4.62, "lon": 55.46,
     "reefType": "花岗岩礁", "depthBand": "2-25 m",
     "keySpecies": ["Acropora formosa", "Pocillopora eydouxi", "Porites lutea"]},
    {"id": "io_zanzibar", "nameCn": "西印度洋·桑给巴尔", "nameEn": "W Indian Ocean - Zanzibar",
     "region": "西印度洋", "subRegion": "坦桑尼亚", "country": "坦桑尼亚", "lat": -6.13, "lon": 39.37,
     "reefType": "岸礁", "depthBand": "1-20 m",
     "keySpecies": ["Acropora austera", "Galaxea fascicularis", "Echinopora gemmacea"]},
    {"id": "io_mauritius", "nameCn": "西印度洋·毛里求斯", "nameEn": "W Indian Ocean - Mauritius",
     "region": "西印度洋", "subRegion": "毛里求斯", "country": "毛里求斯", "lat": -20.15, "lon": 57.50,
     "reefType": "堡礁环礁", "depthBand": "1-25 m",
     "keySpecies": ["Acropora muricata", "Pocillopora verrucosa", "Stylophora pistillata"]},
    {"id": "io_lakshadweep", "nameCn": "北印度洋·拉克沙群岛", "nameEn": "N Indian Ocean - Lakshadweep",
     "region": "西印度洋", "subRegion": "印度拉克沙", "country": "印度", "lat": 10.85, "lon": 72.20,
     "reefType": "环礁", "depthBand": "1-25 m",
     "keySpecies": ["Acropora formosa", "Porites solida", "Pocillopora grandis"]},
    {"id": "me_redsea_jeddah", "nameCn": "红海·吉达", "nameEn": "Red Sea - Jeddah",
     "region": "红海", "subRegion": "红海中段", "country": "沙特阿拉伯", "lat": 21.50, "lon": 39.10,
     "reefType": "断崖礁", "depthBand": "1-30 m",
     "keySpecies": ["Acropora hemprichii", "Stylophora pistillata", "Porites lobata"]},
    {"id": "me_persian_gulf", "nameCn": "波斯湾·阿布扎比", "nameEn": "Persian Gulf - Abu Dhabi",
     "region": "波斯湾", "subRegion": "阿拉伯湾", "country": "阿联酋", "lat": 24.45, "lon": 54.40,
     "reefType": "耐热岸礁", "depthBand": "2-15 m",
     "keySpecies": ["Porites harrisoni", "Acropora downingi", "Cyphastrea microphthalma"]},
]

SITE_BY_ID = {s["id"]: s for s in SITES}
BOUND_KM = 60.0          # ≤60km：可直接用于区域预测/优先级
NEIGHBOUR_KM = 150.0     # 60-150km：只给邻域参考，必须标注
EARTH_R = 6371.0088


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = p2 - p1
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * EARTH_R * math.asin(math.sqrt(a))


def nearest_site(lat: float, lon: float) -> dict[str, Any]:
    best, bestd = None, 1e18
    for s in SITES:
        d = haversine_km(lat, lon, s["lat"], s["lon"])
        if d < bestd:
            best, bestd = s, d
    return {"site": best, "distanceKm": round(bestd, 1)}


def match_point(lat: float | None, lon: float | None) -> dict[str, Any]:
    """任意坐标 → 点位绑定结论（含距离闸门与降级说明）。"""
    if lat is None or lon is None:
        return {"bound": False, "level": "none", "reason": "未提供经纬度，无法绑定监测点位",
                "hint": "上传照片时附带 GPS 坐标即可启用区域往年预测与修复优先级"}
    lat, lon = float(lat), float(lon)
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return {"bound": False, "level": "none", "reason": f"坐标越界：({lat}, {lon})"}

    n = nearest_site(lat, lon)
    s, d = n["site"], n["distanceKm"]
    if d <= BOUND_KM:
        level, bound, note = "bound", True, f"距最近监测点位 {d} km，可直接使用该点位往年热压力与优先级"
    elif d <= NEIGHBOUR_KM:
        level, bound = "neighbourhood", False
        note = (f"距最近监测点位 {s['nameCn']} {d} km，超出口径半径 {BOUND_KM:.0f} km："
                f"仅可作**邻域参考**，不代表本点位实测；不据此给出最终优先级")
    else:
        level, bound = "unbound", False
        note = (f"最近监测点位 {s['nameCn']} 距您 {d} km，超出 {NEIGHBOUR_KM:.0f} km 参考半径："
                f"本点位暂无绑定数据，**不输出**区域往年预测与修复优先级（宁报缺数据，不编结论）")
    return {
        "bound": bound, "level": level, "distanceKm": d,
        "site": {k: s[k] for k in ("id", "nameCn", "nameEn", "region", "subRegion",
                                   "country", "lat", "lon", "reefType", "depthBand",
                                   "keySpecies")},
        "note": note,
        "thresholds": {"boundKm": BOUND_KM, "neighbourKm": NEIGHBOUR_KM},
    }


# ---------------------------------------------------------------- 往年序列
def _load_index() -> dict:
    if INDEX.exists():
        try:
            return json.loads(INDEX.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {"sites": {}, "builtAt": None, "source": "NOAA CRW 5km (NOAA_DHW)"}


def site_history(site_id: str) -> dict | None:
    idx = _load_index()
    return idx.get("sites", {}).get(site_id)


def available_years() -> list[int]:
    idx = _load_index()
    ys = set()
    for s in idx.get("sites", {}).values():
        ys.update(int(y) for y in s.get("years", {}).keys())
    return sorted(ys)


def dhw_level(dhw: float | None) -> str:
    if dhw is None:
        return "无数据"
    if dhw >= 8:
        return "4级：严重白化+死亡风险"
    if dhw >= 4:
        return "3级：白化风险"
    if dhw >= 2:
        return "2级：热应激观察"
    return "1级：无显著热应激"


def regional_history(site_id: str, years: int = 10) -> dict[str, Any]:
    """往年热压力序列（默认最近 10 个完整年）+ 白化年频次 + 重现期。"""
    h = site_history(site_id)
    if not h:
        return {"available": False, "reason": "该点位尚未下载 NOAA 历史序列",
                "hint": "运行 scripts/fetch_noaa_regions.py 补齐"}
    ys = sorted(int(y) for y in h.get("years", {}))
    complete = [y for y in ys if h["years"][str(y)].get("coverageDays", 0) >= 300]
    recent = complete[-years:] if complete else ys[-years:]
    series = []
    for y in recent:
        c = h["years"][str(y)]
        series.append({"year": y, "dhwMax": c.get("dhwMax"), "daysDhw4": c.get("daysDhw4"),
                       "daysDhw8": c.get("daysDhw8"), "baaMax": c.get("baaMax"),
                       "level": dhw_level(c.get("dhwMax")),
                       "coverageDays": c.get("coverageDays")})
    bleaching_years = [s["year"] for s in series if (s.get("dhwMax") or 0) >= 4]
    severe_years = [s["year"] for s in series if (s.get("dhwMax") or 0) >= 8]
    n = max(len(series), 1)
    return {
        "available": True,
        "siteId": site_id,
        "years": recent,
        "series": series,
        "bleachingYears": bleaching_years,
        "severeYears": severe_years,
        "bleachingFrequency": round(len(bleaching_years) / n, 3),
        "severeFrequency": round(len(severe_years) / n, 3),
        "returnPeriodYears": (round(n / len(bleaching_years), 1) if bleaching_years else None),
        "meanDhwMax": round(sum((s.get("dhwMax") or 0) for s in series) / n, 2),
        "trendPerDecade": _trend([(s["year"], s.get("dhwMax") or 0) for s in series]),
        "source": h.get("source", "NOAA CRW 5km"),
        "updatedAt": h.get("updatedAt"),
    }


def _trend(points: list[tuple[int, float]]) -> float | None:
    """最小二乘斜率 ×10（每十年变化），点太少返回 None。"""
    if len(points) < 4:
        return None
    n = len(points)
    mx = sum(p[0] for p in points) / n
    my = sum(p[1] for p in points) / n
    den = sum((p[0] - mx) ** 2 for p in points)
    if den == 0:
        return None
    k = sum((p[0] - mx) * (p[1] - my) for p in points) / den
    return round(k * 10, 2)


def _month_window(months: list[int]) -> str:
    if not months:
        return "—"
    return "、".join(f"{m}月" for m in sorted(set(months)))


def forecast(site_id: str, year: int | None = None) -> dict[str, Any]:
    """该点位「本年状态 + 往年对比 + 投放时间窗」。year 缺省＝数据里最新年份。"""
    h = site_history(site_id)
    if not h:
        return {"available": False, "reason": "该点位尚未下载 NOAA 历史序列"}
    years_map = h.get("years", {})
    latest = max((int(y) for y in years_map), default=None)
    y = int(year) if year else latest
    cur = years_map.get(str(y))
    if cur is None:
        return {"available": False, "year": y, "latestYear": latest,
                "reason": f"无 {y} 年数据（该点位序列覆盖 {min(map(int, years_map)) if years_map else '—'}~{latest}）"}
    hist = regional_history(site_id, years=10)
    others = [c.get("dhwMax") or 0 for yy, c in years_map.items()
              if int(yy) != y and c.get("coverageDays", 0) >= 300]
    typical = round(sum(others) / len(others), 2) if others else None
    anomaly = round((cur.get("dhwMax") or 0) - typical, 2) if typical is not None else None
    peak_month = cur.get("peakMonth")
    return {
        "available": True,
        "siteId": site_id,
        "year": y,
        "latestYear": latest,
        "isPartialYear": (cur.get("coverageDays", 0) < 300),
        "dhwMax": cur.get("dhwMax"), "daysDhw4": cur.get("daysDhw4"), "daysDhw8": cur.get("daysDhw8"),
        "baaMax": cur.get("baaMax"), "level": dhw_level(cur.get("dhwMax")),
        "peakMonth": peak_month,
        "typicalDhwMax": typical, "anomalyVsHistory": anomaly,
        "anomalyNote": (f"比历史均值 {'高' if (anomaly or 0) >= 0 else '低'} {abs(anomaly):.2f} °C-weeks"
                        if anomaly is not None else "历史年份不足，无法对比"),
        "history": hist,
        "deploymentWindow": {
            "recommended": ("避开 " + _month_window(cur.get("hotMonths") or [])) if cur.get("hotMonths") else "全年可投放，避开异常高温月",
            "basis": "按该点位往年逐日 DHW≥4 的月份统计" if cur.get("hotMonths") else "该点位无越阈月份",
            "hotMonths": cur.get("hotMonths") or [],
        },
        "source": h.get("source", "NOAA CRW 5km"),
    }


# ---------------------------------------------------------------- 批量排序（投放优先级用）
def rank_sites(region: str | None = None, year: int | None = None, top: int = 20) -> list[dict]:
    """按「热压力越低 + 白化年频次越低」给出基础排序（供多因子优先级模型调用）。"""
    idx = _load_index()
    out = []
    for sid, h in idx.get("sites", {}).items():
        s = SITE_BY_ID.get(sid)
        if not s:
            continue
        if region and s["region"] != region:
            continue
        f = forecast(sid, year)
        if not f.get("available"):
            continue
        hist = f.get("history") or {}
        out.append({
            "siteId": sid, "nameCn": s["nameCn"], "region": s["region"],
            "country": s["country"], "lat": s["lat"], "lon": s["lon"],
            "dhwMax": f.get("dhwMax"), "level": f.get("level"),
            "bleachingFrequency": hist.get("bleachingFrequency"),
            "severeFrequency": hist.get("severeFrequency"),
            "trendPerDecade": hist.get("trendPerDecade"),
        })
    out.sort(key=lambda r: ((r.get("dhwMax") or 99), (r.get("bleachingFrequency") or 9)))
    return out[:top]


if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "match":
        m = match_point(float(sys.argv[2]), float(sys.argv[3]))
        print(json.dumps(m, ensure_ascii=False, indent=1))
    elif len(sys.argv) > 1 and sys.argv[1] == "forecast":
        print(json.dumps(forecast(sys.argv[2]), ensure_ascii=False, indent=1)[:2000])
    else:
        print(f"点位 {len(SITES)} 个；已下载序列点位 {len(_load_index().get('sites', {}))} 个；"
              f"年份 {available_years()[:3]}...{available_years()[-3:] if available_years() else ''}")
