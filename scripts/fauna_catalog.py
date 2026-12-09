# -*- coding: utf-8 -*-
"""礁栖鱼类 + 底栖动物图鉴（fauna.db）—— 与珊瑚图鉴分开命名、独立成库，可双向联动。
对外接口与 coral_catalog 一致：ensure() / list_items() / get_item() / stats()。
linked 字段存珊瑚图鉴引用（GROUP:海葵 / genus:Acropora），前端据此做双向联动。
"""
from __future__ import annotations
import json, os, re, sqlite3, time
from pathlib import Path

# 服务器部署在 /www/blue-san/scripts/ → ROOT=/www/blue-san；本地在 CODE/scripts/ → ROOT=CODE/
ROOT = Path(os.environ.get("FAUNA_ROOT", str(Path(__file__).resolve().parent.parent)))
DB = ROOT / "data" / "fauna" / "fauna.db"
SEED = ROOT / "data" / "fauna" / "fauna_seed.json"

COLS = ["id", "name", "latin", "genus", "family", "group", "trait", "desc",
        "diet", "habit", "dist", "sizeCn", "danger", "care", "linked",
        "imgUrl", "source", "license", "featured", "seq", "updatedAt"]
INT_COLS = {"featured", "seq"}

# (拉丁名, 中文名, group, family, 特征trait, 尺寸sizeCn, 危险danger, 饲养care, linked)
SEED_ROWS = [
    # ===== 礁栖鱼类 =====
    ("Amphiprion ocellaris", "眼斑双锯鱼（公子小丑）", "礁栖鱼类", "雀鲷科",
     "橙底三道白环，体侧白带边缘全黑，是海葵共生的旗舰物种", "6–9 cm", "无害",
     "易养", "GROUP:海葵"),
    ("Amphiprion clarkii", "克氏双锯鱼（咖啡小丑）", "礁栖鱼类", "雀鲷科",
     "体色多变（棕/橙/黑），双白带尾鳍常呈白色，共生海葵种类最多", "10–15 cm", "咬人（护海葵）",
     "易养", "GROUP:海葵"),
    ("Amphiprion perideraion", "白条双锯鱼（粉红小丑）", "礁栖鱼类", "雀鲷科",
     "粉橙体色，背中线一条细白带延伸至尾柄，体侧另有一道侧白带", "7–9 cm", "无害",
     "易养", "GROUP:海葵"),
    ("Amphiprion frenatus", "白条双锯鱼（番茄小丑）", "礁栖鱼类", "雀鲷科",
     "深红至橙红体色，幼鱼体侧一道白带，成鱼仅头后一道白带", "10–13 cm", "咬人（护海葵）",
     "易养", "GROUP:海葵"),
    ("Premnas biaculeatus", "棘颊双锯鱼（透红小丑）", "礁栖鱼类", "雀鲷科",
     "颊部有发达棘刺，深红体色配三道白带，雌鱼远大于雄鱼", "12–16 cm", "咬人（护海葵）",
     "易养", "GROUP:海葵"),
    ("Zebrasoma veliferum", "大帆倒吊", "礁栖鱼类", "刺尾鱼科",
     "背鳍臀鳍极高呈帆状，体侧黄褐相间宽条纹，受惊时帆收起", "30–38 cm", "尾柄具割刺",
     "易养", ""),
    ("Zebrasoma flavescens", "黄高鳍刺尾鱼（黄金吊）", "礁栖鱼类", "刺尾鱼科",
     "通体柠檬黄，尾柄白色刀刺明显，草食性喜啄食岩石藻类", "18–22 cm", "尾柄具割刺",
     "易养", ""),
    ("Zebrasoma xanthurum", "紫高鳍刺尾鱼（紫吊）", "礁栖鱼类", "刺尾鱼科",
     "深紫蓝体色配亮黄尾鳍，红海特有分布，攻击性较强", "22–26 cm", "尾柄具割刺",
     "中等", ""),
    ("Acanthurus sohal", "红海刺尾鱼（红海吊）", "礁栖鱼类", "刺尾鱼科",
     "红橙色体底配深蓝条纹，胸鳍基部黑斑，红海标志性鱼类", "30–40 cm", "尾柄双割刺，攻击性强",
     "中等", ""),
    ("Acanthurus olivaceus", "橙斑刺尾鱼（一字吊）", "礁栖鱼类", "刺尾鱼科",
     "眼后一道橙色纵向短带如印章，幼鱼纯灰成鱼带黄尾", "25–35 cm", "尾柄具割刺",
     "中等", ""),
    ("Acanthurus leucosternon", "白胸刺尾鱼（粉蓝吊）", "礁栖鱼类", "刺尾鱼科",
     "亮蓝身体白胸黄背鳍，黑脸套白唇，印度洋常见观赏种", "20–25 cm", "尾柄具割刺",
     "中等", ""),
    ("Acanthurus nigricans", "白面刺尾鱼（金眼镜吊）", "礁栖鱼类", "刺尾鱼科",
     "金黄体色，眼周白色围圈如戴金眼镜，尾鳍白色", "20–24 cm", "尾柄具割刺",
     "中等", ""),
    ("Naso lituratus", "橙点前颔鲈（长鼻吊）", "礁栖鱼类", "刺尾鱼科",
     "额前双角突起，橙红唇配橙尾柄刺，黑胸鳍黄背缘", "40–45 cm", "尾柄具割刺",
     "中等", ""),
    ("Naso vlamingii", "瘤前颔鲈（白面吊）", "礁栖鱼类", "刺尾鱼科",
     "额部瘤状突起，体侧蓝色波状细纹带，夜间体色褪灰", "45–50 cm", "尾柄具割刺",
     "中等", ""),
    ("Ctenochaetus tominiensis", "托氏栉齿刺尾鱼（托米尼吊）", "礁栖鱼类", "刺尾鱼科",
     "背鳍橙色尾鳍白色，幼鱼黄背，以细齿梳食底泥有机碎屑", "15–17 cm", "尾柄具割刺",
     "易养", ""),
    ("Chaetodon auriga", "人字蝶（扬帆蝶）", "礁栖鱼类", "蝴蝶鱼科",
     "背鳍前段高扬如帆，体侧人字形黑色斜纹，尾鳍黄", "20–25 cm", "无害",
     "中等", "genus:Acropora"),
    ("Chaetodon ephippium", "鞍背蝴蝶鱼（月光蝶）", "礁栖鱼类", "蝴蝶鱼科",
     "背部大块黑色鞍斑，吻部突出长，幼鱼背鳍有延伸丝带", "22–28 cm", "无害",
     "难养", "genus:Acropora"),
    ("Chaetodon lunula", "月纹蝴蝶鱼（新月蝶）", "礁栖鱼类", "蝴蝶鱼科",
     "眼带上方红色新月斑，体侧弧形细纹，夜行性强", "20–24 cm", "无害",
     "易养", "genus:Acropora"),
    ("Chaetodon semilarvatus", "金蝴蝶鱼（红海黄金蝶）", "礁栖鱼类", "蝴蝶鱼科",
     "通体金黄配蓝色体侧细纹，红海特有，成对活动", "18–22 cm", "无害",
     "难养", "genus:Acropora"),
    ("Chaetodon larvatus", "面罩蝴蝶鱼（红海橙蝶）", "礁栖鱼类", "蝴蝶鱼科",
     "蓝色头面部配橙色体后部，红海浅礁特有，专食珊瑚虫", "12–14 cm", "无害",
     "难养", "genus:Acropora"),
    ("Heniochus acuminatus", "马夫鱼（关刀鱼）", "礁栖鱼类", "蝴蝶鱼科",
     "背鳍第一棘极长如旗杆，黑白双带，成群在礁缘活动", "22–25 cm", "无害",
     "易养", ""),
    ("Forcipiger flavissimus", "黄镊口鱼（尖嘴蝶）", "礁栖鱼类", "蝴蝶鱼科",
     "管状长吻如镊子，通体金黄头黑，能取食石缝甲壳类", "18–22 cm", "无害",
     "中等", ""),
    ("Zanclus cornutus", "角蝶鱼（神像）", "礁栖鱼类", "角蝶鱼科",
     "黑白黄三色宽环带，背鳍丝带延伸，被誉为最美海水鱼之一", "25–30 cm", "尾柄具小刺",
     "极难养", ""),
    ("Pomacanthus imperator", "主刺盖鱼（皇帝神仙）", "礁栖鱼类", "刺盖鱼科",
     "蓝底金黄斜纹呈弧形排列，眼带黑色，幼鱼同心环纹与成鱼迥异", "35–40 cm", "鳃盖具棘",
     "中等", ""),
    ("Pomacanthus asfur", "阿拉伯刺盖鱼（阿拉伯神仙）", "礁栖鱼类", "刺盖鱼科",
     "深蓝体色配宽黄色斜带，尾鳍黄色，红海特有高价种", "35–40 cm", "鳃盖具棘",
     "难养", ""),
    ("Pomacanthus semicirculatus", "半月刺盖鱼（蓝纹神仙）", "礁栖鱼类", "刺盖鱼科",
     "成鱼蓝灰底白色斜纹半环状，幼鱼纯黑配蓝白同心弧纹", "35–40 cm", "鳃盖具棘",
     "易养", ""),
    ("Pygoplites diacanthus", "双棘甲尻鱼（女王神仙）", "礁栖鱼类", "刺盖鱼科",
     "橙黄体色配蓝白纵纹，是全球分布最广的甲尻鱼", "22–26 cm", "鳃盖具棘",
     "难养", ""),
    ("Centropyge bispinosa", "双棘刺尻鱼（火背仙）", "礁栖鱼类", "刺盖鱼科",
     "蓝紫体色配橙红背部细纹，小型神仙中最常见", "8–10 cm", "鳃盖具小棘",
     "易养", ""),
    ("Centropyge heraldi", "赫氏刺尻鱼（黄仙）", "礁栖鱼类", "刺盖鱼科",
     "通体橙黄无纹带，眼周偶有深色环，喜栖珊瑚外礁坡", "8–10 cm", "鳃盖具小棘",
     "易养", ""),
    ("Centropyge loriculus", "火焰刺尻鱼（火焰仙）", "礁栖鱼类", "刺盖鱼科",
     "鲜红体色配5–6道黑色纵带，夏威夷标志小型神仙", "8–10 cm", "鳃盖具小棘",
     "中等", ""),
    ("Genicanthus melanospilos", "黑尾月蝶鱼（蓝点仙）", "礁栖鱼类", "刺盖鱼科",
     "雌雄异色，银白体配黑色细纹，尾鳍黑缘， streaming 游姿独特", "16–20 cm", "鳃盖具小棘",
     "易养", ""),
    ("Chrysiptera cyanea", "蓝豆娘鱼（蓝魔鬼）", "礁栖鱼类", "雀鲷科",
     "亮宝蓝体色，雄鱼尾鳍橙色，易繁殖适应力极强", "6–8 cm", "领地性强会咬鱼",
     "易养", ""),
    ("Chromis viridis", "青光鳃鱼（蓝绿雀鲷）", "礁栖鱼类", "雀鲷科",
     "淡蓝绿银光体色，大群悬游在鹿角珊瑚枝上方避敌", "6–8 cm", "无害",
     "易养", "genus:Acropora"),
    ("Dascyllus trimaculatus", "三点白（三点豆娘）", "礁栖鱼类", "雀鲷科",
     "纯黑体色幼鱼背部三点白斑，成鱼斑渐隐，常与海葵共生", "10–13 cm", "领地性强",
     "易养", "GROUP:海葵"),
    ("Abudefduf vaigiensis", "条纹豆娘鱼（军士长）", "礁栖鱼类", "雀鲷科",
     "蓝绿体色5道深色纵带，大群在浪区上层游动", "16–20 cm", "无害",
     "易养", ""),
    ("Pseudochromis fridmani", "红海草莓（福氏拟雀鲷）", "礁栖鱼类", "拟雀鲷科",
     "通体紫红拟雀鲷，红海特有，常倒悬在洞穴顶", "6–7 cm", "会咬虾",
     "易养", ""),
    ("Synchiropus splendidus", "圆鳍连鳍䲗（麒麟鱼/青蛙鱼）", "礁栖鱼类", "䲗科",
     "蓝绿底橙色迷官纹路，色素细胞罕见，黄昏求偶跃升", "6–7 cm", "皮肤有毒黏液",
     "难养（需活石桡足类）", ""),
    ("Synchiropus picturatus", "彩绘连鳍䲗（绿麒麟）", "礁栖鱼类", "䲗科",
     "绿色底橙色圆斑如印章画，行动跳跃式", "6–7 cm", "皮肤有毒黏液",
     "难养（需活石桡足类）", ""),
    ("Pterois volitans", "蓑鲉（狮子鱼）", "礁栖鱼类", "鲉科",
     "红色宽环纹大扇状胸鳍，背鳍棘剧毒，伏击型捕食者", "30–38 cm", "背鳍棘剧毒",
     "中等", ""),
    ("Dendrochirus zebra", "斑马短鳍蓑鲉（侏儒狮子鱼）", "礁栖鱼类", "鲉科",
     "小型狮子鱼，胸鳍不展开成扇，体侧深色斑马纹", "15–18 cm", "背鳍棘毒",
     "中等", ""),
    ("Balistapus undulatus", "波纹钩鳞鲀（黄炮弹）", "礁栖鱼类", "鳞鲀科",
     "墨绿底橙色波浪纹，第一背鳍棘可竖立锁定，性情凶猛", "25–30 cm", "会咬虾蟹/凶猛",
     "中等", ""),
    ("Odonus niger", "红牙板机鲀（蓝齿炮弹）", "礁栖鱼类", "鳞鲀科",
     "蓝紫色体色尾鳍叉形，红色牙齿外露，群栖外礁流区", "30–35 cm", "会咬虾蟹",
     "易养", ""),
    ("Balistoides viridescens", "绿拟鳞鲀（泰坦炮弹）", "礁栖鱼类", "鳞鲀科",
     "礁区最大炮弹鱼，黄绿底深色网纹，繁殖期攻击潜水员", "60–75 cm", "攻击性强",
     "仅供观赏", ""),
    ("Rhinecanthus aculeatus", "叉斑锉鳞鲀（鸳鸯炮弹）", "礁栖鱼类", "鳞鲀科",
     "体后部橙黄网纹，体侧大块黑斑纹带如抽象画", "25–30 cm", "会咬虾蟹",
     "易养", ""),
    ("Cheilinus undulatus", "波纹唇鱼（苏眉）", "礁栖鱼类", "隆头鱼科",
     "礁区最大隆头鱼，额部隆起，体侧绿色波纹，IUCN濒危", "150–230 cm", "无害（可能有雪卡毒）",
     "仅供观赏（保护物种）", "GROUP:造礁石珊瑚"),
    ("Labroides dimidiatus", "裂唇鱼（清洁鱼/医生鱼）", "礁栖鱼类", "隆头鱼科",
     "蓝白纵带清洁工，在固定清洁站为其他鱼除寄生虫", "9–11 cm", "无害",
     "难养（需持续食物源）", ""),
    ("Thalassoma lunare", "月斑隆头鱼（青衣/绿龙）", "礁栖鱼类", "隆头鱼科",
     "蓝绿体色，胸鳍基部红斑，尾弯月纹，性活跃贪食", "22–28 cm", "会吃虾螺",
     "易养", ""),
    ("Halichoeres melanurus", "尾斑海猪鱼（黄尾黄龙）", "礁栖鱼类", "隆头鱼科",
     "橙黄细纹体色，雄鱼尾鳍黄带黑纹，喜钻砂过夜", "10–12 cm", "会吃管虫",
     "易养", ""),
    ("Cirrhilabrus rubripinnis", "红鳍丝隆头鱼（红鳍仙子龙）", "礁栖鱼类", "隆头鱼科",
     "雄鱼红紫体色大背鳍，群游中层，雌鱼红色素淡", "7–9 cm", "无害",
     "易养", ""),
    ("Scarus frenatus", "条腹鹦嘴鱼（五线鹦哥）", "礁栖鱼类", "鹦嘴鱼科",
     "体侧多道橙绿平行纹，齿板外露，啃食珊瑚骨产白沙", "35–45 cm", "啃珊瑚",
     "仅供观赏", "GROUP:造礁石珊瑚"),
    ("Chlorurus spilurus", "蓝点鹦嘴鱼", "礁栖鱼类", "鹦嘴鱼科",
     "雄鱼蓝绿色配粉红条带，额部隆起，啃珊瑚显著", "30–40 cm", "啃珊瑚",
     "仅供观赏", "GROUP:造礁石珊瑚"),
    ("Gymnothorax favagineus", "豹纹海鳝（豹纹裸胸鳝）", "礁栖鱼类", "海鳝科",
     "黄白底黑色豹纹大斑点，夜行猎手，白天只露头部", "150–200 cm", "咬伤风险",
     "中等", ""),
    ("Gymnothorax undulatus", "波纹裸胸鳝（花海鳝）", "礁栖鱼类", "海鳝科",
     "黄褐底大理石波纹，口内锯齿，夜出捕食", "100–150 cm", "咬伤风险",
     "中等", ""),
    ("Ostracion cubicus", "粒突箱鲀（黄木瓜）", "礁栖鱼类", "箱鲀科",
     "黄色箱状体黑斑点缀，幼鱼鲜艳成鱼转灰蓝，受惊分泌箱鲀毒素", "35–45 cm", "分泌毒素",
     "中等", "genus:Pocillopora"),
    ("Lactoria cornuta", "角箱鲀（牛角）", "礁栖鱼类", "箱鲀科",
     "额头与尾柄各生一对角突，状似牛头，游速慢而独特", "35–45 cm", "分泌毒素",
     "中等", ""),
    ("Arothron hispidus", "纹腹叉鼻鲀（白点河豚）", "礁栖鱼类", "鲀科",
     "灰白底白点密布，腹部放射纹，牙齿如喙可咬碎贝壳", "30–50 cm", "内脏剧毒",
     "易养", ""),
    ("Arothron nigropunctatus", "黑斑叉鼻鲀（狗头）", "礁栖鱼类", "鲀科",
     "蓝灰至黄体色大块黑斑，体色可随环境变深变浅", "25–35 cm", "内脏剧毒",
     "易养", ""),
    ("Diodon holocanthus", "六斑刺鲀（刺狗头）", "礁栖鱼类", "刺鲀科",
     "受惊吞水鼓成刺球，体侧大黑斑一对，大眼可爱", "25–35 cm", "棘刺/内脏毒",
     "易养", ""),
    ("Canthigaster valentini", "瓦氏尖鼻鲀（四王鲀）", "礁栖鱼类", "鲀科",
     "模仿蓑鲉条纹的黑白四纵带小型鲀，腹部白", "9–11 cm", "皮肤有毒",
     "易养", ""),
    ("Pseudanthias squamipinnis", "尾斑拟花鮨（海金鱼）", "礁栖鱼类", "鮨科",
     "雄鱼橙红配鳞斑，雌鱼淡橙，大群逆流悬游礁缘", "12–14 cm", "无害",
     "中等", ""),
    ("Cephalopholis miniata", "红九棘鲈（珊瑚石斑）", "礁栖鱼类", "鮨科",
     "橙红体色密布蓝色小圆斑，栖居洞穴只露头部", "40–50 cm", "大型会吃小鱼",
     "中等", ""),
    ("Plectropomus leopardus", "豹纹鳃棘鲈（东星斑）", "礁栖鱼类", "鮨科",
     "红棕色体配蓝色边框豹纹斑点，名贵食用石斑", "60–80 cm", "大型会吃小鱼",
     "仅供观赏", ""),
    ("Myripristis murdjan", "赤鳃锯鳞鱼（红金鳞鱼）", "礁栖鱼类", "金鳞鱼科",
     "红色大眼夜行鱼，鳃盖后红边，白天躲洞穴成群", "25–30 cm", "无害",
     "易养", ""),
    ("Sargocentron rubrum", "红颖棘金鳞鱼（松鼠鱼）", "礁栖鱼类", "金鳞鱼科",
     "银白体红色纵纹，背鳍棘毒，夜行伏击", "25–32 cm", "背鳍棘毒",
     "易养", ""),
    ("Apogon cyanosoma", "金线天竺鲷（黄金燕）", "礁栖鱼类", "天竺鲷科",
     "银黄体色数道金色纵线，口孵行为，昼伏夜出成群", "7–8 cm", "无害",
     "易养", ""),
    ("Sphaeramia nematoptera", "珠斑大腹天竺鲷（睡衣鱼）", "礁栖鱼类", "天竺鲷科",
     "前半绿后半橙如穿睡衣，胸鳍基黑斑，群栖红树林与礁区", "8–9 cm", "无害",
     "易养", ""),
    ("Valenciennea strigata", "蓝头虾虎（射纹丝虾虎鱼）", "礁栖鱼类", "虾虎鱼科",
     "亮蓝头黄体，口底蓝纹，滤沙习性一秒一勺翻底砂", "16–18 cm", "无害",
     "易养（需厚砂）", ""),
    ("Cryptocentrus cinctus", "黄丝虾虎（黄虾虎）", "礁栖鱼类", "虾虎鱼科",
     "黄色体色变异多，与枪虾共生共居洞穴", "8–10 cm", "无害",
     "易养", ""),
    ("Nemateleotris magnifica", "美丽丝虾虎（火焰虾虎/雷达）", "礁栖鱼类", "虾虎鱼科",
     "前半白后半橙红，背鳍丝状延长，受惊扎进石缝", "7–8 cm", "无害",
     "中等", ""),
    ("Gobiodon okinawae", "冲绳磨塘鳢（绿珊瑚虾虎）", "礁栖鱼类", "虾虎鱼科",
     "亮黄绿色小型虾虎，终生栖居鹿角珊瑚枝杈间", "3–4 cm", "皮肤黏液有毒",
     "中等", "genus:Acropora"),
    ("Ptereleotris evides", "黑尾鳍塘鳢（黑尾雷达）", "礁栖鱼类", "虾虎鱼科",
     "银蓝体色大黑尾鳍，成对悬游中层，胆小", "11–13 cm", "无害",
     "易养", ""),
    ("Plectorhinchus lineatus", "条石鲈（花旦石鲈）", "礁栖鱼类", "石鲈科",
     "幼鱼棕底白纹成鱼黄底黑蓝条带，唇部厚如香肠", "45–55 cm", "无害",
     "中等", ""),
    ("Lutjanus bohar", "红鳍笛鲷（白斑笛鲷）", "礁栖鱼类", "笛鲷科",
     "暗红体色成鱼背部灰白，外礁深水聚群", "70–90 cm", "可能含雪卡毒",
     "仅供观赏", ""),
    ("Caranx ignobilis", "珍鲹（GT/牛港鲹）", "礁栖鱼类", "鲹科",
     "礁区顶级捕食者，银灰厚体，能猎食小鲨鱼海鸟", "120–160 cm", "力量巨大",
     "仅供观赏", ""),
    ("Sphyraena barracuda", "大魣（金梭鱼/海狼）", "礁栖鱼类", "魣科",
     "细长银体深色横斑，獠牙外露，常悬停礁缘", "150–200 cm", "牙利（可能含雪卡毒）",
     "仅供观赏", ""),
    ("Scolopsis bilineata", "双带眶棘鲈（金线鱼）", "礁栖鱼类", "金线鱼科",
     "眼下白色斜带与体侧金线交织，雄鱼尾鳍黄", "20–25 cm", "无害",
     "中等", ""),
    ("Platax pinnatus", "圆燕鱼（蝙蝠鲳）", "礁栖鱼类", "白鲳科",
     "幼鱼鲜橙黑边圆形如浮叶，成鱼银灰高体", "45–60 cm", "无害",
     "中等", ""),
    ("Aeoliscus strigatus", "条纹虾鱼（刀片鱼）", "礁栖鱼类", "虾鱼科",
     "身体透明骨质甲片包裹，头朝下垂直倒游于海胆刺间", "12–15 cm", "无害",
     "难养", "GROUP:海葵"),
    # ===== 底栖动物 =====
    ("Diadema setosum", "冠刺海胆（魔鬼海胆）", "底栖动物", "冠海胆科",
     "黑色长刺密布，体侧五点白斑与橙色眼点，夜行啃食藻类", "刺长15–30 cm", "长刺扎伤（微毒）",
     "不适用", "GROUP:造礁石珊瑚"),
    ("Diadema savignyi", "萨氏冠海胆（长刺海胆）", "底栖动物", "冠海胆科",
     "背中线蓝色亮线是鉴别特征，常集群扎堆", "刺长15–25 cm", "长刺扎伤",
     "不适用", ""),
    ("Echinothrix calamaris", "环刺棘海胆（礼花海胆）", "底栖动物", "冠海胆科",
     "长刺中夹杂彩色环状条纹刺，像礼花棒", "刺长10–20 cm", "长刺扎伤（微毒）",
     "不适用", ""),
    ("Tripneustes gratilla", "梅氏长海胆（马粪海胆）", "底栖动物", "毒棘海胆科",
     "短刺密集呈半球形，常披海藻碎屑伪装", "8–12 cm", "花刺有毒",
     "不适用", ""),
    ("Echinometra mathaei", "卵形海胆（钻纹海胆）", "底栖动物", "裂星海胆科",
     "钻孔栖居岩缝，刺色多变（黑/棕/灰）", "5–8 cm", "扎伤",
     "不适用", ""),
    ("Acanthaster planci", "棘冠海星（魔鬼海星）", "底栖动物", "海星科",
     "10–21腕多刺巨海星，暴发时啃食珊瑚造成礁区大灾", "30–50 cm", "棘刺剧毒",
     "不适用", "genus:Acropora"),
    ("Linckia laevigata", "蓝指海星", "底栖动物", "指海星科",
     "标志性的钴蓝色五指海星，表面光滑无棘", "20–28 cm", "无害",
     "不适用", ""),
    ("Fromia monilis", "珠链海星（孔雀海星）", "底栖动物", "海星科",
     "红橙色体配黑色珠链状网纹，五腕圆盘小巧精致", "8–12 cm", "无害",
     "不适用", ""),
    ("Culcita novaeguineae", "面包海星（馒头海星）", "底栖动物", "瘤海星科",
     "五腕完全融合成五边形面包状，厚实如枕", "20–30 cm", "无害",
     "不适用", ""),
    ("Protoreaster nodosus", "瘤海星（巧克力海星）", "底栖动物", "瘤海星科",
     "背面具锥形骨瘤突起像巧克力豆，滩涂常见", "20–28 cm", "无害",
     "不适用", ""),
    ("Choriaster granulatus", "颗粒海星（枕头海星）", "底栖动物", "指海星科",
     "粉白胖圆五腕如枕头，以碎屑和腐蚀物为食", "20–25 cm", "无害",
     "不适用", ""),
    ("Ophiocoma erinaceus", "刺蛇尾（脆海星）", "底栖动物", "栉蛇尾科",
     "五条细长脆腕受扰自断，黑色带纹，夜行滤食", "腕长10–15 cm", "无害",
     "不适用", ""),
    ("Comaster schlegelii", "许氏羽星（海羽星/羽毛星）", "底栖动物", "栉羽星科",
     "羽状腕分叉如羽毛掸，颜色多样，夜间攀高取食浮游物", "腕展25–35 cm", "无害",
     "不适用", "GROUP:柳珊瑚"),
    ("Comanthina schlegeli", "施氏羽星（彩色羽毛星）", "底栖动物", "栉羽星科",
     "亮黄绿色羽腕，常攀上珊瑚顶端迎流取食", "腕展20–30 cm", "无害",
     "不适用", "GROUP:造礁石珊瑚"),
    ("Holothuria atra", "黑海参", "底栖动物", "海参科",
     "通体墨黑常披细沙，表层滤食，受扰排白丝", "25–50 cm", "无毒",
     "不适用", ""),
    ("Pearsonothuria graeffei", "格氏海参（黑斑海参）", "底栖动物", "海参科",
     "棕黄体黑色疣突，口部黄色领环触手明显", "30–45 cm", "无毒",
     "不适用", ""),
    ("Stichopus chloronotus", "绿刺参（黑刺参）", "底栖动物", "刺参科",
     "黑体配绿色乳突双列，可横断再生", "20–30 cm", "无毒",
     "不适用", ""),
    ("Synapta maculata", "斑锚参（蛇参）", "底栖动物", "锚参科",
     "世界上最长的海参，蛇形条纹可伸缩如橡皮筋", "100–200 cm", "无毒",
     "不适用", ""),
    ("Bohadschia argus", "图纹白尼参（蛇目参）", "底栖动物", "海参科",
     "棕底深色眼状斑纹如蛇目，受扰吐居维氏管", "35–45 cm", "居维氏管刺激",
     "不适用", ""),
    ("Trochus niloticus", "马蹄螺（大马蹄螺）", "底栖动物", "马蹄螺科",
     "大型圆锥螺壳珍珠层厚，经济螺种，啃食岩石藻膜", "壳径10–15 cm", "无害",
     "不适用", ""),
    ("Tectus niloticus", "夜光蝾螺（大蝾螺）", "底栖动物", "蝾螺科",
     "壳面疣突与绿褐色壳皮，珍珠层名贵", "壳径12–18 cm", "无害",
     "不适用", ""),
    ("Monetaria annulus", "环纹货贝（金环宝螺）", "底栖动物", "宝螺科",
     "金黄色壳面中部一圈白环，古代曾作货币", "壳长2–3 cm", "无害",
     "不适用", ""),
    ("Mauritia arabica", "阿拉伯宝螺", "底栖动物", "宝螺科",
     "棕褐壳面白色波浪细纹交错，夜间活动", "壳长5–8 cm", "无害",
     "不适用", ""),
    ("Cypraea tigris", "虎斑宝贝（虎皮宝螺）", "底栖动物", "宝螺科",
     "大型宝螺，乳白壳面遍布深褐斑点如虎皮", "壳长8–12 cm", "无害",
     "不适用", ""),
    ("Conus textile", "织锦芋螺（鸡心螺）", "底栖动物", "芋螺科",
     "橙棕网纹如织锦，鱼食性芋螺，毒矢可致命", "壳长8–12 cm", "剧毒（勿徒手拾取）",
     "不适用", ""),
    ("Conus geographus", "地纹芋螺（致命芋螺）", "底栖动物", "芋螺科",
     "芋螺中毒性最强种，夜出捕鱼，已致人死亡", "壳长8–12 cm", "剧毒（致命）",
     "不适用", ""),
    ("Tridacna squamosa", "鳞砗磲", "底栖动物", "砗磲科",
     "外套膜蓝绿花纹多变，壳面鳞片状突起，共生虫黄藻供能", "壳长30–40 cm", "无害",
     "中等（需强光）", "GROUP:造礁石珊瑚"),
    ("Tridacna maxima", "长砗磲（小砗磲）", "底栖动物", "砗磲科",
     "足丝锚进礁岩深处，外套膜虹彩蓝斑艳丽，分布最广砗磲", "壳长20–35 cm", "无害",
     "中等（需强光）", "GROUP:造礁石珊瑚"),
    ("Tridacna gigas", "大砗磲（巨砗磲）", "底栖动物", "砗磲科",
     "世界最大双壳类可逾1.2米，幼体浮游成体固着", "壳长100–137 cm", "无害",
     "仅供观赏（保护物种）", "GROUP:造礁石珊瑚"),
    ("Octopus cyanea", "蓝章鱼（青蛸）", "底栖动物", "章鱼科",
     "变色拟态大师，几秒切换纹理色彩，夜出猎蟹", "臂展60–90 cm", "无毒（咬伤）",
     "不适用", ""),
    ("Sepioteuthis lessoniana", "莱氏拟乌贼（大尾鱿鱼）", "底栖动物", "枪乌贼科",
     "宽鳍环绕如墨鱼实为鱿鱼，沙地群游", "体长20–35 cm", "无毒",
     "不适用", ""),
    ("Hexabranchus sanguineus", "血红六鳃海蛞蝓（西班牙舞娘）", "底栖动物", "六鳃海牛科",
     "世界最大海蛞蝓，红白裙边游动如弗拉明戈舞裙", "体长15–25 cm", "体表含化学防御",
     "不适用", ""),
    ("Chromodoris quadricolor", "四色多彩海蛞蝓", "底栖动物", "多彩海牛科",
     "蓝白体橙鳃黄触角，红蓝双色缘带，海绵食性", "体长4–6 cm", "体表化学防御",
     "不适用", ""),
    ("Hypselodoris bullockii", "布氏多彩海蛞蝓", "底栖动物", "多彩海牛科",
     "淡紫体色黄缘白点，鳃羽粉色，最上镜海蛞蝓之一", "体长4–7 cm", "体表化学防御",
     "不适用", ""),
    ("Phyllidia varicosa", "多变叶海蛞蝓（斑叶海牛）", "底栖动物", "叶海牛科",
     "黑蓝体背黄色瘤状脊突，硬海绵食性", "体长5–8 cm", "体表化学防御",
     "不适用", ""),
    ("Lysmata amboinensis", "安汶裂鞭虾（清洁虾/医生虾）", "底栖动物", "猬虾科",
     "红白条纹清洁站常客，敢爬进鱼嘴除寄生虫", "体长5–6 cm", "无害",
     "易养", ""),
    ("Stenopus hispidus", "带状鞭藻虾（乐队虾/机械虾）", "底栖动物", "鞭藻虾科",
     "红白长螯拖尾如清洁工，体表硬毛，夜行清洁", "体长6–8 cm", "长螯夹人",
     "中等", ""),
    ("Hymenocera picta", "花纹小丑虾（油彩蜡膜虾）", "底栖动物", "蜡膜虾科",
     "奶白底粉紫圆斑如手绘，专食海星（含棘冠）", "体长5–6 cm", "无害",
     "难养（专食海星）", ""),
    ("Rhynchocinetes durbanensis", "德氏剑额虾（驼背虾）", "底栖动物", "刺虾科",
     "红白条纹驼背小虾，雄虾大螯，洞穴群栖", "体长3–4 cm", "无害",
     "易养", ""),
    ("Grapsus tenuicrustatus", "薄足方蟹（莎莉轻脚蟹）", "底栖动物", "方蟹科",
     "橙红壳紫蓝腿在浪区岩面横飞奔，反应极快难捕捉", "壳宽6–8 cm", "夹伤",
     "不适用", ""),
    ("Carpilius maculatus", "红斑瓢蟹（波纹蟹）", "底栖动物", "扇蟹科",
     "橙红壳配三大黑斑，体内含珊瑚礁毒素不可食用", "壳宽10–15 cm", "含毒素（勿食）",
     "不适用", ""),
    ("Percnon planissimum", "扁走蟹（岩瓷蟹）", "底栖动物", "走蟹科",
     "极扁身形贴合岩面，紫黑长腿在浅礁疾走", "壳宽4–6 cm", "无害",
     "不适用", ""),
    ("Dardanus megistos", "红纹寄居蟹（斑点真寄居蟹）", "底栖动物", "寄居蟹科",
     "白底红斑大眼柄，背负大螺壳，杂食性较强", "体长8–12 cm", "夹伤（会吃螺）",
     "中等", ""),
    ("Paguristes cadenati", "红脚寄居蟹（卡氏栉寄居蟹）", "底栖动物", "寄居蟹科",
     "亮红体色红足，食藻性强，礁区小型寄居蟹", "体长3–5 cm", "无害",
     "易养", ""),
    ("Panulirus versicolor", "杂色龙虾（彩色龙虾）", "底栖动物", "龙虾科",
     "绿蓝白三色长触角无大螯，夜出洞穴觅食", "体长30–40 cm", "棘刺扎手",
     "不适用", ""),
    ("Spirobranchus giganteus", "大圣诞树管虫（圣诞树蠕虫）", "底栖动物", "龙介虫科",
     "钻进活珊瑚骨的双螺旋羽冠，蓝黄橙红五彩，受扰瞬缩", "冠高3–5 cm", "无害",
     "不适用（随珊瑚共生）", "GROUP:造礁石珊瑚"),
    ("Sabellastarte spectabilis", "壮观羽帚虫（羽毛掸虫）", "底栖动物", "缨鳃虫科",
     "棕紫条纹大羽冠如掸子，滤食浮游物，收缩慢", "冠径6–10 cm", "无害",
     "中等", ""),
    ("Hermodice carunculata", "多毛火刺虫（火虫）", "底栖动物", "吻沙蚕科",
     "灰红体白毛簇刚毛如火，触碰产生灼热刺痛", "体长15–30 cm", "刚毛灼刺",
     "不适用", ""),
    ("Chelonia mydas", "绿海龟", "底栖动物", "海龟科",
     "礁区旗舰爬行动物，成体偏草食，国家一级保护", "壳长80–120 cm", "受保护勿扰",
     "不适用（保护物种）", "GROUP:海葵"),
    ("Eretmochelys imbricata", "玳瑁", "底栖动物", "海龟科",
     "鹰喙状吻部，盾片如覆瓦重叠，专食海绵水螅", "壳长70–95 cm", "受保护勿扰",
     "不适用（保护物种）", "GROUP:软珊瑚"),
    ("Laticauda colubrina", "黄唇青环海蛇（海蛇）", "底栖动物", "海蛇科",
     "蓝黑环纹黄唇，可登陆产卵，神经毒强但性情温顺", "体长100–150 cm", "剧毒（勿触）",
     "不适用", ""),
    # ===== 第13轮扩充：常见礁区缺失类群（鲨/鳐/石斑/珊瑚鳟/隆头/裸胸鳝等） =====
    ("Rhincodon typus", "鲸鲨", "礁栖鱼类", "鲸鲨科",
     "世界最大鱼类，背侧蓝灰底白斑点与横纹如星空，滤食浮游生物，常访礁区清洁站", "全长9–12 m", "温和滤食（勿触碰）",
     "不适用（保护物种）", "GROUP:造礁石珊瑚"),
    ("Mobula birostris", "蝠鲼（魔鬼鱼）", "礁栖鱼类", "鲼科",
     "巨大菱形体盘、头鳍如角，胸鳍上下拍击滑翔，常在礁区上空巡游滤食", "翼展5–7 m", "温和（勿触摸翼尖）",
     "不适用（保护物种）", "GROUP:造礁石珊瑚"),
    ("Epinephelus merra", "蜂巢石斑鱼", "礁栖鱼类", "鮨科",
     "体布蜂巢状六角褐斑，伏卧礁盘伺机突袭小鱼，是礁区常见伏击捕食者", "体长15–25 cm", "无害（不主动攻击）",
     "中等", "GROUP:造礁石珊瑚"),
    ("Coris gaimard", "红带蝴蝶隆头鱼", "礁栖鱼类", "隆头科",
     "幼鱼橙红带白斑、成鱼青绿带红纹，翻找珊瑚缝隙觅食小型无脊椎", "体长20–30 cm", "无害",
     "中等", "GROUP:造礁石珊瑚"),
    ("Bodianus perditio", "金带普提鱼（狐狸脸）", "礁栖鱼类", "隆头科",
     "体侧金黄宽纵带、吻部细长突出，沿礁坡巡游啄食贝类与海胆", "体长25–40 cm", "无害",
     "中等", "GROUP:海胆"),
    ("Gymnothorax javanicus", "爪哇裸胸鳝（巨斑海鳗）", "礁栖鱼类", "鳗鲡科",
     "黄褐体布黑斑网纹，昼伏礁洞夜出捕食，头部常探出洞口呼吸", "体长100–200 cm", "咬人（勿伸手入洞）",
     "不适用", "GROUP:造礁石珊瑚"),
    ("Scomberomorus commerson", "康氏马鲛（鲅鱼）", "礁栖鱼类", "鲭科",
     "体侧青灰带深色波状横纹，流线型高速巡游，礁区外缘追击鱼群", "体长90–120 cm", "无害（大型游钓鱼）",
     "不适用", "GROUP:造礁石珊瑚"),
    ("Manta alfredi", "珊瑚礁蝠鲼", "礁栖鱼类", "鲼科",
     "较蝠鲼体盘更圆、常驻礁区，头鳍卷曲滤食，个体斑纹可像指纹般识别", "翼展3–5 m", "温和（勿触摸）",
     "不适用（保护物种）", "GROUP:造礁石珊瑚"),
    ("Ostreopsis ovata", "卵形舌甲藻（底栖甲藻）", "底栖动物", "甲藻科",
     "微小底栖甲藻，附生于大型藻与珊瑚表面，密集时可形成褐色薄层并产生藻毒素", "细胞约30–50 μm", "藻毒（勿接触）",
     "不适用", "GROUP:大型藻"),
]

GROUP_DEFAULT = {
    "礁栖鱼类": dict(
        diet="杂食性（按种各异：草食/肉食/浮游生物食性）",
        habit="白日活动于礁缘或礁坪，夜间入洞穴歇息",
        desc="印度洋—太平洋热带礁区常见礁栖鱼类，与造礁石珊瑚共同构成珊瑚礁生态系统的重要组分。",
        dist="印度洋—太平洋热带礁区（红海/东南亚/澳洲大堡礁/南海诸岛）",
        source="蓝珊珊瑚卫士·礁栖动物图鉴",
    ),
    "底栖动物": dict(
        diet="底栖滤食/刮食/捕食（按种各异）",
        habit="营底栖或固着生活，多夜行，是礁区基底生态的重要组成",
        desc="珊瑚礁底栖动物类群，包括棘皮动物、软体动物、甲壳动物、多毛类与礁区爬行类，在礁区物质循环中作用关键。",
        dist="印度洋—太平洋热带礁区及潮间带",
        source="蓝珊珊瑚卫士·礁栖动物图鉴",
    ),
}

FIELDS = COLS


def _slug(text):
    return re.sub(r"[^a-z0-9]+", "-", str(text or "").lower()).strip("-")


def _conn():
    DB.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(DB))
    con.row_factory = sqlite3.Row
    con.execute('CREATE TABLE IF NOT EXISTS fauna ("id" TEXT PRIMARY KEY)')
    for c in COLS:
        typ = "INTEGER" if c in INT_COLS else "TEXT"
        try:
            con.execute(f'ALTER TABLE fauna ADD COLUMN "{c}" {typ}')
        except sqlite3.OperationalError:
            pass
    con.commit()
    return con


def _row_to_dict(row):
    d = {k: row[k] for k in row.keys()}
    d["featured"] = bool(d.get("featured"))
    return d


def _build_rows():
    rows = []
    for i, (latin, name, group, family, trait, size, danger, care, linked) in enumerate(SEED_ROWS):
        t = GROUP_DEFAULT.get(group, GROUP_DEFAULT["礁栖鱼类"])
        genus = latin.split()[0] if latin else ""
        rows.append({
            "id": "fauna-" + _slug(latin), "name": name, "latin": latin,
            "genus": genus, "family": family, "group": group,
            "trait": trait,
            "desc": trait + "。" + t["desc"],
            "diet": t["diet"], "habit": t["habit"], "dist": t["dist"],
            "sizeCn": size, "danger": danger, "care": care,
            "linked": linked, "imgUrl": f"/mp/assets/img/fauna/{_slug(latin)}.jpg",
            "source": t["source"], "license": "",
            "featured": 1 if i < 12 else 0, "seq": i,
            "updatedAt": time.strftime("%Y-%m-%d %H:%M:%S"),
        })
    return rows


def seed_import(overwrite=True):
    con = _conn()
    quoted = ", ".join(f'"{c}"' for c in COLS)
    marks = ", ".join("?" for _ in COLS)
    upd = ", ".join(f'"{c}"=excluded."{c}"' for c in COLS if c != "id")
    rows = _build_rows()
    for r in rows:
        con.execute(
            f'INSERT INTO fauna ({quoted}) VALUES ({marks}) '
            f'ON CONFLICT(id) DO UPDATE SET {upd}',
            [r.get(c) for c in COLS])
    con.commit()
    n = con.execute("SELECT COUNT(*) c FROM fauna").fetchone()["c"]
    con.close()
    return n


def init(reload=False):
    con = _conn()
    con.execute('CREATE TABLE IF NOT EXISTS fauna ("id" TEXT PRIMARY KEY)')
    con.commit(); con.close()
    if reload or con_total() == 0:
        seed_import()


def con_total():
    con = _conn()
    try:
        return con.execute("SELECT COUNT(*) c FROM fauna").fetchone()["c"]
    finally:
        con.close()


def ensure():
    init()


def list_items(q="", group="", genus="", family="", linked="", limit=50, offset=0):
    ensure()
    where, args = [], []
    if q:
        like = f"%{q.strip()}%"
        where.append('(name LIKE ? OR latin LIKE ? OR genus LIKE ? OR "desc" LIKE ? OR family LIKE ? OR trait LIKE ?)')
        args += [like] * 6
    if group:
        where.append('"group" = ?'); args.append(group)
    if genus:
        where.append('genus = ?'); args.append(genus)
    if family:
        where.append('family = ?'); args.append(family)
    if linked:
        where.append('linked LIKE ?'); args.append(f"%{linked}%")
    clause = ("WHERE " + " AND ".join(where)) if where else ""
    con = _conn()
    try:
        total = con.execute(f'SELECT COUNT(*) c FROM fauna {clause}', args).fetchone()["c"]
        rows = con.execute(
            f'SELECT * FROM fauna {clause} ORDER BY featured DESC, seq ASC, name ASC '
            f'LIMIT ? OFFSET ?',
            args + [max(1, min(int(limit or 50), 5000)), max(0, int(offset or 0))]).fetchall()
        return total, [_row_to_dict(r) for r in rows]
    finally:
        con.close()


def get_item(item_id):
    ensure()
    con = _conn()
    try:
        row = con.execute('SELECT * FROM fauna WHERE id=?', (item_id,)).fetchone()
        return _row_to_dict(row) if row else None
    finally:
        con.close()


def stats():
    ensure()
    con = _conn()
    try:
        total = con.execute("SELECT COUNT(*) c FROM fauna").fetchone()["c"]
        groups = [{"group": r["group"], "count": r["c"]}
                  for r in con.execute('SELECT "group", COUNT(*) c FROM fauna GROUP BY "group"')]
        families = con.execute('SELECT COUNT(DISTINCT family) c FROM fauna').fetchone()["c"]
        genera = con.execute('SELECT COUNT(DISTINCT genus) c FROM fauna').fetchone()["c"]
        linked = con.execute("SELECT COUNT(*) c FROM fauna WHERE linked<>''").fetchone()["c"]
        return {"total": total, "groups": groups, "families": families,
                "genera": genera, "linkedToCorals": linked}
    finally:
        con.close()


if __name__ == "__main__":
    import sys
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    n = seed_import()
    print("fauna.db rows:", n)
    print(json.dumps(stats(), ensure_ascii=False))
