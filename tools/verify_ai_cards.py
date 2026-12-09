# -*- coding: utf-8 -*-
"""AI 页新卡片渲染验证：白化五级判定 / 种级研判卡 / 藻类行 / 技术卡文案"""
import sys
from pathlib import Path
from playwright.sync_api import sync_playwright

OUT = Path(r"D:\blue-coral-guardian\CODE\logs\ui_verify")
OUT.mkdir(parents=True, exist_ok=True)
IMG = r"C:\Users\xie weijie\AppData\Local\Temp\bl12.jpg"
BASE = "http://127.0.0.1:8000"

with sync_playwright() as p:
    browser = p.chromium.launch(channel="msedge", headless=True)
    pg = browser.new_page(viewport={"width": 430, "height": 2600})
    errors = []
    pg.on("pageerror", lambda e: errors.append(str(e)))
    pg.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    pg.goto(BASE + "/#/ai", wait_until="networkidle")
    pg.wait_for_timeout(1500)
    # 选图 → 分析
    with pg.expect_file_chooser() as fc:
        pg.click(".ai-upload-area")
    fc.value.set_files(IMG)
    pg.wait_for_timeout(600)
    pg.click(".btn-start")
    # 等分析完成（结果态出现）
    pg.wait_for_selector(".res-card", timeout=120000)
    pg.wait_for_timeout(2500)
    # 滚动加载懒注入
    pg.evaluate("window.scrollTo(0, 300)")
    pg.wait_for_timeout(800)

    full = pg.inner_text("body")
    checks = []
    def ck(name, ok, extra=""):
        checks.append((name, ok, extra))
        print(("✅" if ok else "❌"), name, extra)

    ck("白化卡五级判定（重度白化）", "重度白化" in full)
    ck("判定含主导状态（完全白化为主）", "完全白化为主" in full)
    ck("四分构成（部分白化/完全白化/死亡珊瑚）", ("部分白化" in full and "完全白化" in full and "死亡珊瑚" in full))
    ck("五级标准说明", "五级" in full and ("30–60%" in full or "30-60%" in full))
    ck("白化≠死亡说明", ("白化" in full and "虫黄藻" in full))
    ck("种级研判卡", "珊瑚种类研判" in full)
    ck("种级候选排序", "候选排序" in full)
    ck("覆盖卡其他行（鱼类/其他）", "鱼类/其他" in full)
    ck("藻类检出（>0）", "藻类覆盖" in full and "0.0%" not in full.split("藻类覆盖")[1][:20])
    ck("健康活珊瑚命名", "健康活珊瑚" in full)
    ck("技术卡·SegFormer 专业文案", "SegFormer-B2" in full)
    ck("技术卡·ViT 专业文案", "NOAA PIFSC ESD 微调 ViT" in full)
    ck("技术卡·边界专业文案", "适用边界经量化实测" in full)
    ck("种级探针专业文案", "BioCLIP 视觉-语言嵌入" in full)

    # 截图（分段全页）
    pg.screenshot(path=str(OUT / "ai_result_full.png"), full_page=True)
    print("screenshot:", OUT / "ai_result_full.png")
    print("pageerrors:", len(errors))
    for e in errors[:5]:
        print("  ERR:", e[:160])
    browser.close()
    failed = [c for c in checks if not c[1]]
    print(f"\n通过 {len(checks)-len(failed)}/{len(checks)}")
    sys.exit(1 if (failed or errors) else 0)
