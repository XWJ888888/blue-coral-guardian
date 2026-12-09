#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""APP 多模态对话：意图识别 + 上下文记忆 + 工具调度
================================================================
不依赖外部大模型（无需下载/微调权重）：
  · 意图识别：中文关键词规则 + 置信度，覆盖 5 类意图
  · 工具调度：复用 AgentRuntime（图片类问题走完整 17 工具链）
  · 上下文：会话 ID → SQLite 记忆池 + 内存最近轮
  · 知识边界：知识库无命中时如实说明，不编造
意图类型：science(科普) / assess(生态评估) / species(物种鉴定) /
          risk(风险查询) / report(报告生成) / general(通用)
"""
from __future__ import annotations

import re
import time
import uuid
from collections import defaultdict, deque

_RULES = [
    ("greet",   r"^(你好|您好|hi|hello|嗨|哈喽|谢谢|感谢|再见|拜拜)"),
    ("species", r"什么种|哪种|什么珊瑚|物种|鉴定|学名|.*属于.*属|珊瑚叫什么|识别.*珊瑚"),
    ("risk",    r"风险|白化|热应激|预警|危险|长棘海星|敌害|温度|DHW"),
    ("report",  r"报告|导出|存档|生成.*pdf|下载"),
    ("assess",  r"评估|覆盖|健康|优先级|修复|投放|巡查|监测"),
    ("science", r"科普|是什么|为什么|怎么|如何|介绍|知识|保育|保护"),
]
_SESSIONS: dict[str, deque] = defaultdict(lambda: deque(maxlen=12))


def classify_intent(text: str) -> dict:
    t = (text or "").strip()
    hits = []
    for intent, pattern in _RULES:
        m = re.search(pattern, t)
        if m:
            hits.append((intent, len(m.group(0))))
    if not hits:
        return {"intent": "general", "confidence": 0.45, "matched": []}
    hits.sort(key=lambda x: -x[1])
    intent, length = hits[0]
    conf = min(0.95, 0.6 + 0.08 * length + 0.05 * (len(hits) - 1))
    return {"intent": intent, "confidence": round(conf, 2),
            "matched": [h[0] for h in hits]}


def remember(session_id: str, role: str, content: str):
    _SESSIONS[session_id or "default"].append(
        {"role": role, "content": str(content)[:600], "at": time.time()})


def context(session_id: str) -> list[dict]:
    return list(_SESSIONS.get(session_id or "default", []))


def new_session() -> str:
    return uuid.uuid4().hex[:12]


# 最近一次联网检索的来源（api.py 读取后放进响应，前端渲染可点击来源卡）
LAST_SOURCES: list[dict] = []

# 时效性问题（年份/最新/事件等）知识库天然覆盖不了，直接优先联网
_TIME_HINT = re.compile(r"20\d{2}|最新|最近|今年|新闻|事件|哪一年|现在有|刚刚发生")


def _kb_overlap(h0: dict, question: str) -> int:
    """查询实词与 top1 条目（标题+段落）的词面重合数，用于判定 KB 是否真的相关。
    BM25 中文二元组粒度太宽（任何含'珊瑚'的问句都能得分），需二次校验。"""
    title = str(h0.get("title") or "")
    hay = title + str(h0.get("section") or "") + str(h0.get("text") or h0.get("content") or "")[:120]
    zh = re.findall(r"[\u4e00-\u9fa5]", question)
    stop = set("的了和与及或在对为是有不个我你他这那及其之以于而从被将把等一二三四五吗什么怎么如何")
    grams = {"".join(zh[i:i + 2]) for i in range(len(zh) - 1)} - stop
    return sum(1 for g in grams if g in hay)


def web_answer(question: str, max_n: int = 4) -> tuple[str, list[dict]]:
    """联网检索并组织成带来源的回答。失败返回 ("", [])。"""
    try:
        try:
            from . import websearch
        except ImportError:
            import websearch  # 独立模块加载（Lite 服务）时走这里
        # 查询清理：去掉疑问词/口语填充，保留核心名词短语（否则 Bing 会
        # 匹配到"2025年 百度百科"这类通用页，与问题无关）
        q = re.sub(r"[？?！!。，,、]", " ", question)
        q = re.sub(r"有哪些|是什么情况|是什么|怎么回事|怎么样|为什么|怎么办|如何|请问|帮我查|查一下|告诉我|一下", " ", q)
        q = re.sub(r"\s+", " ", q).strip() or question.strip()
        hits = websearch.search(q, k=max_n)
        if not hits:
            return "", []
        LAST_SOURCES.clear()
        LAST_SOURCES.extend(hits[:max_n])
        import random as _rd
        openers = ["我上网查了一下相关资料：\n",
                   "帮你检索了网上的资料，一并附上来源：\n",
                   "这个问题我联网查了查，找到这些内容：\n"]
        lines = [openers[_rd.randrange(len(openers))]]
        for i, h in enumerate(hits[:max_n], 1):
            t = h.get("title") or ""
            sn = (h.get("snippet") or "").strip()
            seg = f"{i}. {t}"
            if sn:
                seg += f"\n{sn[:160]}"
            lines.append(seg)
        lines.append("\n📎 来源（点击可查看原文）：")
        for h in hits[:max_n]:
            lines.append(f"· {h.get('title','')[:40]} → {h.get('url','')}")
        return "\n\n".join(lines), list(LAST_SOURCES)
    except Exception:
        return "", []


def describe_image(res: dict) -> str:
    """把一次识别的工具结果转成一段自然、具体的图像文字描述。
    用户问"这张图是什么/描述一下"时，先给这段完整描述，再按意图补充结论。
    所有内容均来自真实工具输出，不编造。"""
    r = res.get("result") or {}
    if not r:
        return ""
    hc = r.get("healthComposition") or {}
    seg = []
    if hc.get("available"):
        comp = {c.get("key"): c for c in (hc.get("components") or [])}

        def pct(k):
            """珊瑚内部构成占比（share，0~1）→ 百分数。与白化卡口径一致。"""
            c = comp.get(k) or {}
            return round(float(c.get("share") or 0) * 100, 1)

        # coralCoverPct / algaePct / substratePct 均为 0~1 小数，统一 ×100 转百分数
        total_coral = round(float(hc.get("coralCoverPct") or 0) * 100, 1)
        algae = round(float(hc.get("algaePct") or 0) * 100, 1)
        substrate = round(float(hc.get("substratePct") or 0) * 100, 1)
        seg.append(f"画面里珊瑚总覆盖约 {total_coral}%：按珊瑚内部构成分，健康活珊瑚 {pct('healthy')}%、"
                   f"部分白化 {pct('partial')}%、完全白化 {pct('complete')}%、死亡 {pct('dead')}%"
                   f"（四项合计 100%）。")
        seg.append(f"非珊瑚区域：藻类 {algae}%、沙砾底质 {substrate}%。")
        vd = hc.get("verdict") or {}
        if vd.get("text"):
            t = str(vd["text"]).removeprefix("综合判定：").strip()
            seg.append(f"综合判定：{t}。")
    else:
        cover = r.get("cover") or {}
        if cover:
            seg.append(f"画面里珊瑚总覆盖约 {round(float(cover.get('coralTotalPct') or 0) * 100, 1)}%，"
                       f"藻类 {round(float(cover.get('algaePct') or 0) * 100, 1)}%，"
                       f"沙砾底质 {round(float(cover.get('substratePct') or 0) * 100, 1)}%。")
    sp = (r.get("species") or {}).get("top1") or {}
    if sp.get("scientificName"):
        conf = sp.get("confidenceText") or sp.get("certainty") or ""
        seg.append(f"最可能的珊瑚种类：{sp.get('nameCn') or ''}（{sp['scientificName']}）"
                   + (f"，判定把握{conf}" if conf else "") + "。")
    th = (r.get("thermal") or {}).get("forecast") or {}
    if th.get("available"):
        seg.append(f"结合坐标查询 NOAA：该海区 {th.get('year') or ''} 年热压力峰值 "
                   f"{th.get('dhwMax')} DHW（{th.get('level')}），为画面里的白化提供了气候背景。")
    q = r.get("quality") or r.get("captureQuality") or {}
    if isinstance(q, dict) and q.get("level"):
        seg.append(f"拍摄质量自检：{q.get('level')}。"
                   + ("照片条件良好，以上指标可信度较高。" if str(q.get("level")) in ("优", "良", "good")
                      else "建议参考「拍摄建议」重拍可提升判定精度。"))
    return "".join(seg)


def build_answer(intent: str, res: dict, question: str) -> str:
    """把工具结果编排成专业易懂的自然语言，附风险说明。"""
    r = res.get("result") or {}
    if not r:
        return ("本次未取得可用的识别结果，建议重新上传清晰的珊瑚照片。"
                "我不会在信息不足时编造生态结论。")
    desc = describe_image(res)
    parts = []
    grade = r.get("bleachGrade") or {}
    if grade.get("available"):
        parts.append(f"白化等级：{grade['level']}（白化像素占比 {grade['bleachedRatio']:.0%}）")
    sp = (r.get("species") or {}).get("top1") or {}
    if sp.get("scientificName"):
        parts.append(f"物种判定：{sp.get('nameCn') or ''}（{sp['scientificName']}）")
    cots = r.get("cots") or {}
    if cots.get("available") and cots.get("count", 0) > 0:
        parts.append(f"检出 {cots['count']} 处疑似长棘海星，{cots['level']}风险，建议安排水下核查")
    th = (r.get("thermal") or {}).get("forecast") or {}
    if th.get("available"):
        parts.append(f"热压力：{th.get('dhwMax')} DHW（{th.get('level')}）")
    pri = r.get("priority") or {}
    if pri.get("label"):
        parts.append(f"投放优先级：{pri['label']}（{pri.get('level') or ''}）")
    if not parts:
        # 没有可量化的结论时，图像描述本身就是有价值的回答
        if desc:
            return "我仔细看了这张照片，给你描述一下：\n" + desc
        return "已收到您的照片，但未能提取出明确的生态指标，建议补充点位信息或重拍。"
    # 图片类回答 = 图像描述（用户要的"文字描述这张图"）+ 按意图给重点结论
    q = (question or "").strip()
    want_desc = desc and (intent == "science"
                          or re.search(r"描述|介绍.*图|看看|说.{0,3}什么|什么情况|怎么样", q))
    ans = ""
    if want_desc:
        ans += "我仔细看了这张照片，给你描述一下：\n" + desc + "\n\n"
    ans += "；".join(parts) + "。"
    # 知识边界：低置信/存疑如实说明
    if grade.get("needsReview") or (sp.get("displayConfidence") or 0) < 0.25:
        ans += " 部分结论置信度偏低，已自动转入人工复核，请结合现场核查后再决策。"
    # 带图提问仅在明确知识型问法时追加联网检索（"这张照片是什么情况"这类
    # 指代性问题联网只会返回无关网页，不予触发）
    if q and re.search(r"为什么|怎么|如何|什么区别|区别|保护|分级|标准|修复|适合|危害", q):
        web_text, _ = web_answer(q)
        if web_text:
            ans += "\n\n" + web_text
    return ans


def no_image_answer(intent: str, question: str, kb_hits: list | None = None,
                    context: dict | None = None) -> str:
    """无图对话：科普给知识库；带识别上下文/坐标时实时查 NOAA 给实况结论。"""
    ctx = context or {}
    q = (question or "").strip()
    # 问候 / 闲聊 / 能力询问：给多样、有人情味的回答
    if intent == "greet":
        import random as _rd
        greetings = ["你好呀！我是蓝珊 AI 🪸\n可以上传珊瑚照片让我识别，也可以直接问我珊瑚知识、白化等级、修复建议——不识别也能随时问。",
                     "嗨，很高兴见到你！\n想聊聊这片海？上传一张水下照片，或者问问我「什么是珊瑚白化」「浮潜怎么保护珊瑚」都可以。",
                     "你好！随时为您服务 🌊\n试试：传一张珊瑚照片看 AI 研判，或问「长棘海星怎么防治」这类保育问题。"]
        return greetings[_rd.randrange(len(greetings))]
    if intent == "general" and re.search(r"你会(什么|干嘛|做什么)|能(做|干)什么|怎么用|帮助|help", q, re.I):
        return ("我能做这些：\n"
                "1️⃣ 珊瑚识别研判——上传照片，AI 给出覆盖率、健康构成、白化五级分级与种级判定；\n"
                "2️⃣ 知识问答——珊瑚生物学、白化机制、保护法规、修复方法，随问随答；\n"
                "3️⃣ 实时评估——结合你的坐标查 NOAA 热压力，给投放/修复建议；\n"
                "4️⃣ 报告生成——完成研判后可导出中英文保育报告。")
    # —— 结合当前识别结果 + NOAA 实时数据回答 ——
    # 仅当问句真的在问"当下/此地"的实况时才走 NOAA；纯知识型问法（如"什么是白化"）
    # 即使带着识别上下文也应落到知识库，避免答非所问。
    live_words = re.search(r"现在|当下|适合|投放|建议|这片|该海区|本地|实况|热压力|风险|怎么样|如何处理|怎么办", q)
    if ctx and live_words:
        parts = []
        if ctx.get("species"):
            taxon = ctx.get("species")
            if ctx.get("scientificName"):
                taxon += f"（{ctx['scientificName']}）"
            parts.append(f"当前识别物种为 {taxon}")
        if ctx.get("bleachGrade") or ctx.get("bleach"):
            parts.append(f"白化判读 {ctx.get('bleachGrade') or ctx.get('bleach')}")
        lat, lon, year = ctx.get("lat"), ctx.get("lon"), ctx.get("year")
        if lat is not None and lon is not None:
            try:
                import noaa_live as NL
                c = NL.context_for(lat, lon, year)
                if c.get("ok"):
                    parts.append(
                        f"该坐标 {c['year']} 年 NOAA 热压力 DHW {c['dhwMax']}、"
                        f"{c['baaLabel']}（{c['verdict']}）"
                        + (f"，{c['anomalyNote']}" if c.get("anomalyNote") else ""))
                    parts.append(f"数据来源：{c['source']}")
                else:
                    parts.append(f"NOAA 实时查询暂不可用：{c.get('error', '')}")
            except Exception:
                pass
        if parts and intent in ("risk", "assess", "species", "science"):
            return "；".join(parts) + "。" + (
                " 如需修复优先级与中英报告，请点识别页的「专业版」完成一次完整研判。"
                if intent in ("assess", "risk") else "")
    kb_strong = bool(kb_hits) and float((kb_hits[0] or {}).get("score") or 0) >= 0.5 \
        and _kb_overlap(kb_hits[0], q) >= 2 and not _TIME_HINT.search(q)
    kb_weak = bool(kb_hits) and not kb_strong
    # 时效性问题：知识库覆盖不了，联网优先
    wants_web = _TIME_HINT.search(q) is not None
    knowledge_intent = intent == "science" or (intent in ("risk", "assess", "species", "general")
                                               and not live_words)
    if knowledge_intent:
        # —— 知识库强命中：直接用库内专业条目回答 ——
        if kb_strong and not wants_web:
            items = [h for h in kb_hits[:3]
                     if isinstance(h, dict) and (h.get("text") or h.get("content"))]
            if items:
                import random as _rd
                openers = ["帮你查了知识库，说说这个：\n",
                           "这个问题正好在我的知识范围内：\n",
                           "来聊聊这个话题 👇\n",
                           "根据知识库资料，给你讲清楚：\n",
                           "好问题！以下是相关要点：\n"]
                lines = [openers[_rd.randrange(len(openers))]]
                for h in items:
                    title = h.get("title") or ""
                    body = h.get("text") or h.get("content") or ""
                    doc = h.get("doc") or ""
                    block = f"【{title}】{body}" if title else str(body)
                    if doc and len(items) > 1:
                        block += f"\n（来源：{doc}）"
                    lines.append(block.strip()[:400])
                return "\n\n".join(lines)
        # —— 知识库没有/弱命中：联网检索（像豆包一样找网页资料并给来源）——
        web_text, web_srcs = web_answer(question)
        if web_text:
            return web_text
        if kb_weak:
            h0 = kb_hits[0]
            return (f"这个问题我的知识库只有部分相关内容（【{h0.get('title','')}】），"
                    "暂时没有更权威的联网资料可引用。建议参考 GB/T 45025-2024"
                    "《珊瑚礁生态修复监测和效果评估技术指南》或联系海洋保育机构获取权威资料。")
        return ("这个问题我目前的知识库没有可靠收录，联网检索也没找到可信资料，"
                "不能给您编造生态结论。建议参考 GB/T 45025-2024"
                "《珊瑚礁生态修复监测和效果评估技术指南》或联系海洋保育机构获取权威资料。")
    guide = {
        "species": "请上传一张清晰的珊瑚照片，我会给出唯一的种级判定与置信度。",
        "risk": "请上传礁区照片并（可选）选择点位年份，我会评估白化等级与热压力风险。",
        "assess": "请上传照片并绑定监测点位，我会输出覆盖率、健康等级与修复优先级。",
        "report": "请先完成一次识别研判，我即可生成中英文保育报告供下载。",
    }
    return guide.get(intent, "您好，我是蓝珊 AI 管护助手。可以上传水下照片，或问我珊瑚保育相关问题。")
