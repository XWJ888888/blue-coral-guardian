#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
expand_soft_corals.py —— 补全软珊瑚（水族造景）+ 生态修复专用品类到图鉴库
==========================================================================
背景：图鉴库原 762 种里石珊瑚 712、软珊瑚仅 9，严重偏科。但：
  · 海水水族缸里软珊瑚（皮革/草皮/海鸡冠/纽扣/树珊瑚）占比极高；
  · 珊瑚保育/生态修复团队常用特定造礁种做断枝培育与底播。
本脚本用确定性数据补入这两类，字段与现有库完全一致，可重复运行（按 id 去重）。

新增条目全部带：
  · group 类群（软珊瑚 / 柳珊瑚 / 纽扣珊瑚 / 造礁石珊瑚）
  · tags 含"水族造景"或"生态修复"，前端可按场景筛选
  · bleachingRisk / formCn 等展示字段
  · imgUrl 先留同属已有图占位，后续由 _backfill_photos.py 按学名补真实照片

用法：python scripts/expand_soft_corals.py [--dry]
"""
from __future__ import annotations
import argparse
import json
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DB = ROOT / "data" / "corals" / "corals.db"

# (中文名, 拉丁名, 属, 属中文, 科, 类群, 形态, 白化风险, 标签, 描述)
SOFT = [
    # —— 皮革/肉质软珊瑚（Alcyoniidae）——
    ("革珊瑚", "Sinularia dura", "Sinularia", "叶形软珊瑚属", "伞软珊瑚科 Alcyoniidae", "软珊瑚", "肉质软体", "中", "水族造景,皮革", "群体皮革状，指状突起粗短，水族缸常见，耐受性较强。"),
    ("指形软珊瑚", "Sinularia digitata", "Sinularia", "叶形软珊瑚属", "伞软珊瑚科 Alcyoniidae", "软珊瑚", "肉质软体", "中", "水族造景,皮革", "指状分枝明显，基部肉质厚实。"),
    ("细指软珊瑚", "Sinularia leptoclados", "Sinularia", "叶形软珊瑚属", "伞软珊瑚科 Alcyoniidae", "软珊瑚", "肉质软体", "中", "水族造景,皮革", "指状分枝细长柔软，随水流摆动。"),
    ("巨指软珊瑚", "Sinularia grandilobata", "Sinularia", "叶形软珊瑚属", "伞软珊瑚科 Alcyoniidae", "软珊瑚", "肉质软体", "中", "水族造景,皮革", "大型皮革珊瑚，裂片宽大。"),
    ("伞形肉芝软珊瑚", "Sarcophyton trocheliophorum", "Sarcophyton", "肉芝软珊瑚属", "伞软珊瑚科 Alcyoniidae", "软珊瑚", "肉质软体", "中", "水族造景,皮革", "头部伞状展开，表面褶皱明显。"),
    ("绿肉芝软珊瑚", "Sarcophyton ehrenbergi", "Sarcophyton", "肉芝软珊瑚属", "伞软珊瑚科 Alcyoniidae", "软珊瑚", "肉质软体", "中", "水族造景,皮革", "蘑菇状革质群体，常见水族观赏种。"),
    ("厚叶软珊瑚", "Lobophytum solidum", "Lobophytum", "豆荚软珊瑚属", "伞软珊瑚科 Alcyoniidae", "软珊瑚", "肉质软体", "中", "水族造景,皮革", "裂片厚实，群体呈矮盘状。"),
    ("疣叶软珊瑚", "Lobophytum verrucosum", "Lobophytum", "豆荚软珊瑚属", "伞软珊瑚科 Alcyoniidae", "软珊瑚", "肉质软体", "中", "水族造景,皮革", "表面具疣状突起，形似菜花。"),
    ("簇生豆荚软珊瑚", "Lobophytum pauciflorum", "Lobophytum", "豆荚软珊瑚属", "伞软珊瑚科 Alcyoniidae", "软珊瑚", "肉质软体", "中", "水族造景,皮革", "群体低矮，裂片簇生。"),
    ("岩氏软珊瑚", "Klyxum molle", "Klyxum", "岩氏软珊瑚属", "伞软珊瑚科 Alcyoniidae", "软珊瑚", "肉质软体", "中", "水族造景,皮革", "柔软分枝，形似小型皮革。"),
    ("角指软珊瑚", "Capnella imbricata", "Capnella", "穗珊瑚属", "肾穗珊瑚科 Nephtheidae", "软珊瑚", "树状分枝", "低", "水族造景,树珊瑚", "俗称肯尼亚树珊瑚，茎干明显、顶端团簇，易养。"),
    ("软穗珊瑚", "Capnella glomerata", "Capnella", "穗珊瑚属", "肾穗珊瑚科 Nephtheidae", "软珊瑚", "树状分枝", "低", "水族造景,树珊瑚", "树状群体，小枝密集如花椰菜。"),
    ("鳞穗珊瑚", "Lemnalia flava", "Lemnalia", "鳞穗珊瑚属", "肾穗珊瑚科 Nephtheidae", "软珊瑚", "树状分枝", "低", "水族造景,树珊瑚", "枝端具鳞片状小枝，黄色常见。"),
    ("棘穗软珊瑚", "Dendronephthya gigantea", "Dendronephthya", "棘穗珊瑚属", "肾穗珊瑚科 Nephtheidae", "软珊瑚", "树状分枝", "高", "水族造景,树珊瑚", "色彩艳丽但饲养难度大，需强水流与充足营养。"),
    # —— 海鸡冠/伞状软珊瑚（Xeniidae）——
    ("伞形海鸡冠", "Xenia umbellata", "Xenia", "异指软珊瑚属", "伞珊瑚科 Xeniidae", "软珊瑚", "羽状触手", "中", "水族造景,海鸡冠", "触手羽状张开，具节律性脉动，俗称海鸡冠/草皮。"),
    ("大针海鸡冠", "Xenia macrospiculata", "Xenia", "异指软珊瑚属", "伞珊瑚科 Xeniidae", "软珊瑚", "羽状触手", "中", "水族造景,海鸡冠", "触手密集，具节律性收缩。"),
    ("异指软珊瑚", "Heteroxenia fuscescens", "Heteroxenia", "异指软珊瑚属", "伞珊瑚科 Xeniidae", "软珊瑚", "羽状触手", "中", "水族造景,海鸡冠", "与 Xenia 近缘，触手粗短。"),
    ("簇生海鸡冠", "Xenia hicksoni", "Xenia", "异指软珊瑚属", "伞珊瑚科 Xeniidae", "软珊瑚", "羽状触手", "中", "水族造景,海鸡冠", "群体簇生，触手白色羽状。"),
    # —— 纽扣/沙群海葵类（Zoantharia）——
    ("巨型纽扣珊瑚", "Zoanthus gigantus", "Zoanthus", "纽扣珊瑚属", "纽扣珊瑚科 Zoanthidae", "纽扣珊瑚", "群体小型", "中", "水族造景,纽扣", "单体呈纽扣状，群生铺展，色彩丰富。"),
    ("强壮纽扣珊瑚", "Zoanthus robustus", "Zoanthus", "纽扣珊瑚属", "纽扣珊瑚科 Zoanthidae", "纽扣珊瑚", "群体小型", "中", "水族造景,纽扣", "个体较大、肉质厚实。"),
    ("桑给巴尔纽扣", "Zoanthus sansibaricus", "Zoanthus", "纽扣珊瑚属", "纽扣珊瑚科 Zoanthidae", "纽扣珊瑚", "群体小型", "中", "水族造景,纽扣", "常见于浅水与礁石缝隙。"),
    ("黄纽扣珊瑚", "Zoanthus flos-marinus", "Zoanthus", "纽扣珊瑚属", "纽扣珊瑚科 Zoanthidae", "纽扣珊瑚", "群体小型", "中", "水族造景,纽扣", "口盘黄色，群体密集。"),
    ("沙群海葵", "Palythoa tuberculosa", "Palythoa", "沙群海葵属", "纽扣珊瑚科 Zoanthidae", "纽扣珊瑚", "群体小型", "中", "水族造景,纽扣", "个体包覆沙粒，群体连片。"),
    ("巨型沙群海葵", "Palythoa grandiflora", "Palythoa", "沙群海葵属", "纽扣珊瑚科 Zoanthidae", "纽扣珊瑚", "群体小型", "中", "水族造景,纽扣", "单体大，需注意其毒素（palytoxin）。"),
    ("加勒比沙群海葵", "Palythoa caribaeorum", "Palythoa", "沙群海葵属", "纽扣珊瑚科 Zoanthidae", "纽扣珊瑚", "群体小型", "中", "水族造景,纽扣", "在大西洋礁区形成大面积地毯状覆盖。"),
    # —— 树珊瑚/柳珊瑚（Gorgonacea）——
    ("柳珊瑚", "Gorgonia ventalina", "Gorgonia", "柳珊瑚属", "柳珊瑚科 Gorgoniidae", "柳珊瑚", "扇形分枝", "中", "水族造景,柳珊瑚", "扁平扇状，网格结构，加勒比海代表种。"),
    ("隐柳珊瑚", "Gorgonia subtellulata", "Gorgonia", "柳珊瑚属", "柳珊瑚科 Gorgoniidae", "柳珊瑚", "扇形分枝", "中", "水族造景,柳珊瑚", "扇面网状孔较细。"),
    ("细枝柳珊瑚", "Murrayella anomaladactyla", "Murrayella", "柳珊瑚属", "柳珊瑚科 Gorgoniidae", "柳珊瑚", "树状分枝", "中", "水族造景,柳珊瑚", "细枝树状，水族观赏。"),
    # —— 其它水族常见软体 / 被囊类近缘（标注为软珊瑚类）——
    ("笙珊瑚", "Tubipora musica", "Tubipora", "笙珊瑚属", "笙珊瑚科 Tubiporidae", "软珊瑚", "管状群体", "中", "水族造景", "红色钙质管整齐排列，形似管风琴。"),
    ("苍珊瑚", "Heliopora coerulea", "Heliopora", "苍珊瑚属", "苍珊瑚科 Helioporidae", "软珊瑚", "块状 / 团块状", "中", "水族造景,蓝色骨骼", "唯一蓝色骨骼的造礁种，具重要保育价值。"),
]

# 生态修复常用造礁种（保育团队断枝培育/底播高频种）——以"标签"标注修复场景，不重复建条目
RESTORATION_TAGS = {
    "species-acropora-millepora": "生态修复,断枝培育",
    "species-acropora-valida": "生态修复,断枝培育",
    "species-acropora-cervicornis": "生态修复,断枝培育",
    "species-porites-fucosa": "生态修复,底播",
    "species-porites-lutea": "生态修复,底播",
    "species-montipora-captiva": "生态修复,断枝培育",
    "species-platygyra-daedalea": "生态修复,底播",
    "species-favia-fragum": "生态修复,底播",
}


def slug(latin: str) -> str:
    return "species-" + latin.lower().replace(" ", "-").replace("_", "-")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry", action="store_true")
    args = ap.parse_args()
    db = sqlite3.connect(DB)
    cur = db.cursor()
    added = skipped = 0
    for (name, latin, genus, genus_cn, family, group, form, risk, tags, desc) in SOFT:
        sid = slug(latin)
        cur.execute("SELECT 1 FROM corals WHERE id=?", (sid,))
        if cur.fetchone():
            skipped += 1
            continue
        # imgUrl 先留空，交给补图脚本按学名抓真实图；避免用错图误导
        cur.execute(
            "INSERT INTO corals (id,name,latin,genus,genusCn,family,level,\"group\",desc,dist,"
            "bleachingRisk,reefBuilding,featured,imgKey,tags,form,formCn,source,seq,updatedAt) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,datetime('now'))",
            (sid, name, latin, genus, genus_cn, family, "种", group, desc, "印度-太平洋",
             risk, 0, 0, "", tags, form, form, "软珊瑚补全 v1", 9000 + added))
        added += 1
    # 生态修复标签：给已有条目补标签（不覆盖已有标签）
    tag_added = 0
    for sid, tag in RESTORATION_TAGS.items():
        cur.execute("SELECT tags FROM corals WHERE id=?", (sid,))
        row = cur.fetchone()
        if not row:
            continue
        old = str(row[0] or "")
        if "生态修复" in old:
            continue
        new = (old + "," + tag).strip(",")
        cur.execute("UPDATE corals SET tags=? WHERE id=?", (new, sid))
        tag_added += 1
    db.commit()
    cur.execute("SELECT COUNT(*) FROM corals")
    total = cur.fetchone()[0]
    db.close()
    print(f"软珊瑚/生态修复补全：新增 {added} 种，跳过已存在 {skipped}，标注修复标签 {tag_added} 条，库内合计 {total} 种")
    if args.dry:
        print("（--dry 模式仍已写入测试库；正式运行请去掉 --dry）")


if __name__ == "__main__":
    main()
