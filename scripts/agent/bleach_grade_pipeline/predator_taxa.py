#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""珊瑚天敌物种清单与威胁分级。

分级依据：
  primary   — 直接大量捕食/啃食造礁石珊瑚，有明确文献记录
  secondary — 局部/条件性取食珊瑚，或主要取食珊瑚共生生物
  occasional— 偶发啃食，或争议性记录

物种来源：fauna_corpus 已有 142 类 + 文献常见珊瑚捕食者补充。
"""
from __future__ import annotations

# 名称 -> (中文名, 威胁级, 类群, iNat 搜索名)
PREDATORS = {
    "Acanthaster_planci": ("棘冠海星/长棘海星", "primary", "棘皮", "Acanthaster planci"),
    "Acanthaster_brevispinus": ("短棘冠海星", "primary", "棘皮", "Acanthaster brevispinus"),
    "Culcita_novaeguineae": ("面包海星", "secondary", "棘皮", "Culcita novaeguineae"),
    "Protoreaster_nodosus": ("瘤海星", "secondary", "棘皮", "Protoreaster nodosus"),
    "Choriaster_granulatus": ("粒皮海星", "occasional", "棘皮", "Choriaster granulatus"),
    "Diadema_setosum": ("刺冠海胆", "primary", "棘皮", "Diadema setosum"),
    "Diadema_savignyi": ("萨氏刺冠海胆", "primary", "棘皮", "Diadema savignyi"),
    "Echinothrix_calamaris": ("环刺海胆", "primary", "棘皮", "Echinothrix calamaris"),
    "Echinometra_mathaei": ("梅氏海胆", "secondary", "棘皮", "Echinometra mathaei"),
    "Tripneustes_gratilla": ("白刺海胆", "secondary", "棘皮", "Tripneustes gratilla"),
    "Chaetodon_auriga": ("铜带蝴蝶鱼", "secondary", "鱼类", "Chaetodon auriga"),
    "Chaetodon_ephippium": ("鞍带蝴蝶鱼", "primary", "鱼类", "Chaetodon ephippium"),
    "Chaetodon_larvatus": ("黄吻蝴蝶鱼", "primary", "鱼类", "Chaetodon larvatus"),
    "Chaetodon_lunula": ("新月蝴蝶鱼", "primary", "鱼类", "Chaetodon lunula"),
    "Chaetodon_semilarvatus": ("拟黄吻蝴蝶鱼", "primary", "鱼类", "Chaetodon semilarvatus"),
    "Forcipiger_flavissimus": ("黄镊口鱼", "occasional", "鱼类", "Forcipiger flavissimus"),
    "Heniochus_acuminatus": ("假神仙鱼", "secondary", "鱼类", "Heniochus acuminatus"),
    "Chlorurus_spilatus": ("青鹦嘴鱼", "secondary", "鱼类", "Chlorurus spilurus"),
    "Scarus_frenatus": ("福氏鹦嘴鱼", "secondary", "鱼类", "Scarus frenatus"),
    "Carpilius_maculatus": ("红斑瓢蟹", "primary", "甲壳", "Carpilius maculatus"),
    "Grapsus_tenuicrustatus": ("细纹方蟹", "occasional", "甲壳", "Grapsus tenuicrustatus"),
    "Percnon_planissimum": ("平纹扁蟹", "occasional", "甲壳", "Percnon planissimum"),
    "Dardanus_megistos": ("大寄居蟹", "occasional", "甲壳", "Dardanus megistos"),
    "Conus_geographus": ("芋螺", "occasional", "软体", "Conus geographus"),
    "Conus_textile": ("织锦芋螺", "occasional", "软体", "Conus textile"),
    "Hymenocera_picta": ("花纹细螯蟹/海葵蟹", "occasional", "甲壳", "Hymenocera picta"),
    "Arothron_nigropunctatus": ("黑点叉鼻鲀", "secondary", "鱼类", "Arothron nigropunctatus"),
    "Arothron_hispidus": ("星点叉鼻鲀", "secondary", "鱼类", "Arothron hispidus"),
    "Balistoides_viridescens": ("绿拟鳞鲀", "secondary", "鱼类", "Balistoides viridescens"),
    "Pterois_volitans": ("魔鬼蓑鲉", "occasional", "鱼类", "Pterois volitans"),
}

# 明确排除：不属于天敌，避免混淆
EXCLUDE_NOTE = ("以下虽在 fauna_corpus 但非珊瑚天敌：Amphiprion 属(小丑鱼,共生)、"
                "Labroides dimidiatus(清洁鱼)、Chelonia mydas(绿海龟,主要食草)、"
                "Tridacna 属(砗磲,共生)、Manta/Rhincodon(滤食)、大多数雀鲷/隆头鱼。")

PRIMARY = sorted(k for k, v in PREDATORS.items() if v[1] == "primary")
SECONDARY = sorted(k for k, v in PREDATORS.items() if v[1] == "secondary")
OCCASIONAL = sorted(k for k, v in PREDATORS.items() if v[1] == "occasional")


def summary():
    return {
        "total": len(PREDATORS),
        "primary": len(PRIMARY),
        "secondary": len(SECONDARY),
        "occasional": len(OCCASIONAL),
        "primary_list": PRIMARY,
        "exclude_note": EXCLUDE_NOTE,
    }


if __name__ == "__main__":
    import json
    print(json.dumps(summary(), ensure_ascii=False, indent=2))
