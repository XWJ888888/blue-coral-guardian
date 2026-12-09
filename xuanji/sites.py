#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""海域站点注册表（单一事实源）。

设计目标：扩展新海域时，只在本文件追加一条 SITES 记录，
研判专家（workbench）、NOAA 档案队列（build_archive_regions）、
前端站点选择（flows）都从此处派生，避免多处硬编码不同步。

字段：
  name   站点显示名（唯一键）
  lat/lon 中心坐标（用于 NOAA CRW 格点取样）
  sea    所属海区（用于分组与跨海域泛化提示）
  region 地理大区（南海 / 珊瑚三角区 / 其他印太…），供后续按区统计精度
  archive 42 年档案是否已纳入（False 时走 NOAA 实时降级通道）
"""
from __future__ import annotations

# (name, lat, lon, sea, region, archive_ready)
_ROWS = [
    ("西沙·永乐环礁", 16.834, 112.338, "西沙群岛", "南海", True),
    ("西沙·宣德群岛", 17.100, 112.500, "西沙群岛", "南海", True),
    ("西沙·浪花礁", 16.100, 112.700, "西沙群岛", "南海", True),
    ("中沙·黄岩岛", 15.500, 117.800, "中沙群岛", "南海", True),
    ("东沙群岛", 20.800, 116.800, "东沙群岛", "南海", True),
    ("南沙·美济礁", 9.900, 115.500, "南沙群岛", "南海", True),
    ("南沙·永暑礁", 9.550, 112.900, "南沙群岛", "南海", True),
    ("南沙·礼乐滩", 10.800, 116.300, "南沙群岛", "南海", True),
    ("南沙·万安滩", 7.800, 111.800, "南沙群岛", "南海", True),
    ("南沙·礁区中枢", 10.500, 114.500, "南沙群岛", "南海", True),
    ("海南·三亚", 18.250, 109.500, "海南近岸", "南海", True),
    ("海南·文昌", 18.500, 110.000, "海南近岸", "南海", True),
    ("珊瑚三角区·帕劳", 7.300, 134.300, "帕劳", "珊瑚三角区", True),
    ("珊瑚三角区·美娜多", 1.800, 124.800, "印尼苏拉威西", "珊瑚三角区", True),
    ("珊瑚三角区·四王群岛", -0.200, 130.300, "印尼巴布亚", "珊瑚三角区", True),
    ("珊瑚三角区·金贝湾", -5.200, 150.800, "巴布亚新几内亚", "珊瑚三角区", False),
    ("珊瑚三角区·所罗门", -9.200, 160.300, "所罗门群岛", "珊瑚三角区", False),
]

SITES = [
    {"name": n, "lat": la, "lon": lo, "sea": sea, "region": reg, "archiveReady": ok}
    for (n, la, lo, sea, reg, ok) in _ROWS
]

# 兼容既有调用：站点名 -> (lat, lon)
SITE_COORD = {s["name"]: (s["lat"], s["lon"]) for s in SITES}

# flows 下拉选项：按注册表顺序生成，不再手工维护
SITE_OPTIONS = [s["name"] for s in SITES]

# 物种专家的「所在礁域」选项，按大区聚合去重
REGION_OPTIONS = list(dict.fromkeys(s["region"] for s in SITES))

# 大区 -> 简短标签（用于跨海域泛化提示）
REGION_LABEL = {
    "南海": "南海（数据库主场，精度较高）",
    "珊瑚三角区": "珊瑚三角区（跨海域泛化有限，需现场复核）",
}


def get(name: str) -> dict | None:
    """按站点名取完整记录；未知站点返回 None。"""
    return next((s for s in SITES if s["name"] == name), None)


def region_of(name: str) -> str:
    s = get(name)
    return s["region"] if s else "南海"


def coord(name: str, default: str = "西沙·永乐环礁") -> tuple:
    return SITE_COORD.get(name) or SITE_COORD[default]


def generalization_note(name: str) -> str:
    """跨海域泛化提示：主场海区不提示，其他海区给出证据边界。"""
    s = get(name)
    if not s or s["region"] == "南海":
        return ""
    return REGION_LABEL.get(s["region"], "非主场海域，属种判读须现场复核")
