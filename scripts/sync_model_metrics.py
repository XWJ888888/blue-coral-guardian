# -*- coding: utf-8 -*-
"""
训练后指标同步脚本 —— 一份指标，三处展示自动对齐
=====================================================
数据源（唯一真相）：CODE/data/agent/metrics.json

它把最新训练指标自动写入两个展示位：
  1) web/mp/pages/knowledge/tech-engine.js  → 科普「技术引擎 · 实时能力」
     说明：该面板运行时实时 fetch /agent/v2/capabilities（后端直接读 metrics.json），
     本脚本只需保证 metrics.json 为最新即可，无需改前端代码。
  2) web/mp/utils/i18n.js 的 METRIC_OVERRIDES → AI识别页「模型能力与使用边界」卡
  3) web/index.html 的能力表格              → 官网落地页同款卡片

用法：
  python scripts/sync_model_metrics.py            # 从默认 metrics.json 同步
  python scripts/sync_model_metrics.py --check    # 只检查是否已是最新，不改文件

挂钩：train_species_probe.py 写 metrics.json 后会自动调用本脚本；
      其它训练脚本产出新指标后，手动跑一次本脚本即可。
"""
import argparse
import json
import re
import sqlite3
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]          # CODE/
METRICS = ROOT / "data/agent/metrics.json"
CATALOG_DB = ROOT / "data/corals/corals.db"
I18N = ROOT / "web/mp/utils/i18n.js"
INDEX = ROOT / "web/index.html"


def catalog_counts():
    """从图鉴库读取真实收录规模：物种数、属数。库不存在时返回 0，不阻断同步。"""
    try:
        con = sqlite3.connect(str(CATALOG_DB))
        n_species = con.execute("SELECT COUNT(*) FROM corals").fetchone()[0]
        n_genera = con.execute("SELECT COUNT(DISTINCT genus) FROM corals").fetchone()[0]
        con.close()
        return int(n_species), int(n_genera)
    except Exception:
        return 0, 0

BEGIN = "/* AUTO_METRICS_BEGIN */"
END = "/* AUTO_METRICS_END */"
HTML_BEGIN = "<!-- AUTO_CAP_BEGIN -->"
HTML_END = "<!-- AUTO_CAP_END -->"


def load_metrics():
    return json.loads(METRICS.read_text(encoding="utf-8"))


def fmt_pct(v, digits=1):
    return f"{(float(v or 0) * 100):.{digits}f}%"


def fmt_int(v):
    return f"{int(v or 0):,}"


def derive(m):
    """从 metrics.json 抽出所有展示需要的数字。"""
    b = m.get("bleachingModel") or {}
    bt = b.get("test") or {}
    sp = m.get("speciesEval") or {}
    tta = ((m.get("speciesTTA") or {}).get("abTest")) or {}
    seg = m.get("segmentation") or {}
    tc = m.get("thermalCoverage") or {}
    cat_species, cat_genera = catalog_counts()
    return {
        "bleach_acc": fmt_pct(bt.get("accuracy")),                       # 90.0%
        "bleach_f1": f"{float(bt.get('f1') or 0):.3f}",                  # 0.866
        "bleach_recall": fmt_pct(bt.get("recall")),                      # 85.7%
        "bleach_n": fmt_int(bt.get("n")),                                # 1,560
        "catalog_species": fmt_int(cat_species),                         # 734 图鉴收录物种
        "catalog_genera": fmt_int(cat_genera),                           # 165 图鉴收录属
        "species": fmt_int(sp.get("species")),                           # 446 探针可鉴别物种
        "probe_top1": fmt_pct(sp.get("probeTop1")),
        "probe_top3": fmt_pct(sp.get("probeTop3")),
        "tta_single": fmt_pct(tta.get("singleViewTop1"), 2),             # 92.89%
        "tta_multi": fmt_pct(tta.get("multiViewTop1"), 2),               # 94.92%
        "tta_gain": fmt_pct(tta.get("gain"), 2),                         # 2.03%
        "seg_classes": fmt_int(seg.get("classes")),                      # 40
        "years": tc.get("years") or "",
        "updated": m.get("updatedAt") or "",
    }


def i18n_block(d):
    """生成完整的 METRIC_OVERRIDES 数组（静态措辞 + 随训练变化的数值）。
    整个数组由本脚本管理，训练后跑一次即全量刷新，不会遗漏或重复。"""
    return "\n".join([
        "const METRIC_OVERRIDES = [",
        f"  // ===== 由 scripts/sync_model_metrics.py 自动生成（源 metrics.json {d['updated']}），请勿手改 =====",
        f"  ['珊瑚属识别 · 34 属', '图鉴收录 {d['catalog_species']} 种 / {d['catalog_genera']} 属 · AI 可鉴别 {d['species']} 种'],",
        "  ['礁区语义分割 · 40 类底栖', '礁区底栖群落语义分割 · Coralscapes 40 类'],",
        "  ['基于 Coralscapes 数据集（2075 图 / 39 类像素级标注）训练的分割模型， 逐像素区分活珊瑚/白化/死亡/藻类/沙砾，输出覆盖率百分比。 在官方验证集上 mIoU 0.548（活珊瑚 IoU 0.711、白化珊瑚 0.786）',",
        "   'SegFormer-B2 语义分割网络，基于 Coralscapes 国际基准数据集（2,075 张巡测影像 / 39 类像素级标注）训练；逐像元判别活珊瑚、白化、死亡珊瑚、藻类与底质等功能群并输出覆盖率。官方验证集 mIoU 0.548（活珊瑚 IoU 0.711、白化珊瑚 0.786），1024px 原生分辨率推理'],",
        "  ['白化状态识别 · 分类模型', '白化状态判别 · NOAA PIFSC 微调 ViT'],",
        "  ['区分健康 / 白化 / 死亡，在第三方独立数据集（10,382 张，哈希零重叠） 上二分类准确率 98.21%。注：白化状态由分类模型判定， 与上方「白化珊瑚%」的像素口径不同，前者更可靠',",
        f"   '健康 / 白化 / 死亡三态判别：NOAA PIFSC ESD 微调 ViT，留出测试集 {d['bleach_n']} 张（准确率 {d['bleach_acc']}、宏 F1 {d['bleach_f1']}）。判别结果与分割掩膜融合为「珊瑚健康构成」，并按白化监测五级分级（健康 / 轻度 / 中度 / 重度 / 死亡）输出最终判定，全页同一口径'],",
        f"  ['98.21%', '{d['bleach_acc']}'],",
        f"  ['10,382 张', '{d['bleach_n']} 张'],",
        "  ['说明：白化状态由**分类模型**（', '说明：白化状态由白化判别模型「'],",
        "  ['）判定； 上方「白化珊瑚%」是像素覆盖率，两者口径不同，前者更可靠',",
        "   '」判定；上方「白化珊瑚%」是像素覆盖率口径，两者口径不同，判别模型结论更可靠'],",
        "  ['noaa-bleach-2class', 'NOAA 微调 ViT'],",
        "  ['已量化的使用边界', '已量化的适用边界与使用建议'],",
        "  ['实测：拍摄深度 ≤8m 时覆盖率估计误差 ≤2.2%；15m 以上浑浊水域显著失效。 建议拍摄深度 ≤10m 或使用补光灯；结果仅供保育决策参考',",
        "   '适用边界经量化实测：拍摄深度 ≤8 m 时覆盖率估计误差 ≤2.2%；≥15 m 浑浊水体性能显著退化。使用建议：拍摄深度 ≤10 m 或人工补光，同一测点多角度重复取样；输出结果供保育决策参考，非法定监测结论'],",
        "  // 标题保持简洁：不加「实测」日期后缀，最新指标在正文卡片展示。",
        f"  ['准确率 90.0%、宏 F1 0.866', '准确率 {d['bleach_acc']}、宏 F1 {d['bleach_f1']}、白化召回 {d['bleach_recall']}（NOAA 独立测试集 n={d['bleach_n']}）'],",
        "]",
    ])


def html_block(d):
    """生成 index.html 能力表格的数据行。"""
    return "\n".join([
        "      <tr>",
        "        <td><b>白化判读</b></td>",
        f"        <td>健康/轻度/中度/重度/死亡五级分级，NOAA PIFSC 微调 ViT 独立测试集（n={d['bleach_n']}）准确率 {d['bleach_acc']}、宏 F1 {d['bleach_f1']}、白化召回 {d['bleach_recall']}</td>",
        "        <td>判读对象是「照片」，不能替代逐株现场普查；浑浊/深水照片置信度会下降</td>",
        "      </tr>",
        "      <tr>",
        "        <td><b>种级鉴别</b></td>",
        f"        <td>图鉴收录 {d['catalog_species']} 种 / {d['catalog_genera']} 属；其中 BioCLIP 探针可鉴别 {d['species']} 种，独立测试集 top-1 {d['probe_top1']} / top-3 {d['probe_top3']}；线上多视角 TTA A/B 由 {d['tta_single']}→{d['tta_multi']}（+{d['tta_gain']}）</td>",
        "        <td>每类平均仅 ~11 张训练图，形态近似种（如鹿角珊瑚属内）易混淆；正式记录建议专家按骨骼形态复核</td>",
        "      </tr>",
        "      <tr>",
        "        <td><b>覆盖率量化</b></td>",
        f"        <td>{d['seg_classes']} 类底质逐像素分割 + 多视角 TTA，输出珊瑚/藻类/底质构成</td>",
        "        <td>基于标准样方照片训练；广角鱼眼照片会低估覆盖率，建议 1m² 样框拍摄</td>",
        "      </tr>",
    ])


def update_i18n(text, d, check=False):
    block = i18n_block(d)
    # 标记块包住整个 const METRIC_OVERRIDES = [...] 声明
    pat = re.compile(re.escape(BEGIN) + r"\s*const METRIC_OVERRIDES = \[.*?\]\s*" + re.escape(END), re.S)
    replacement = BEGIN + "\n" + block + "\n" + END
    if not pat.search(text):
        raise RuntimeError("i18n.js 缺少 AUTO_METRICS 标记块")
    new = pat.sub(lambda _: replacement, text, count=1)
    return (new == text), new


def update_index(text, d, check=False):
    block = html_block(d)
    pat = re.compile(re.escape(HTML_BEGIN) + r".*?" + re.escape(HTML_END), re.S)
    replacement = HTML_BEGIN + "\n" + block + "\n      " + HTML_END
    if not pat.search(text):
        raise RuntimeError("index.html 缺少 AUTO_CAP 标记块")
    new = pat.sub(lambda _: replacement, text, count=1)
    return (new == text), new


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true", help="只检查是否已同步，不改文件")
    args = ap.parse_args()

    m = load_metrics()
    d = derive(m)
    print(f"[sync] metrics.updatedAt = {d['updated']}")
    print(f"[sync] 白化 {d['bleach_acc']}/F1 {d['bleach_f1']}/召回 {d['bleach_recall']} · "
          f"图鉴 {d['catalog_species']} 种/{d['catalog_genera']} 属 · "
          f"探针可鉴别 {d['species']} 种 top1 {d['probe_top1']} · TTA {d['tta_single']}→{d['tta_multi']}")

    i18n_same, i18n_new = update_i18n(I18N.read_text(encoding="utf-8"), d, args.check)
    idx_same, idx_new = update_index(INDEX.read_text(encoding="utf-8"), d, args.check)

    if args.check:
        print(f"[sync] CHECK i18n={'OK' if i18n_same else 'OUTDATED'} index={'OK' if idx_same else 'OUTDATED'}")
        return 0 if (i18n_same and idx_same) else 1

    if not i18n_same:
        I18N.write_text(i18n_new, encoding="utf-8")
        print("[sync] 已更新 web/mp/utils/i18n.js")
    if not idx_same:
        INDEX.write_text(idx_new, encoding="utf-8")
        print("[sync] 已更新 web/index.html")
    if i18n_same and idx_same:
        print("[sync] 两处已是最新，无需改动")
    print("[sync] 科普技术引擎实时读 /agent/v2/capabilities，metrics.json 更新后自动生效")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
