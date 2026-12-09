#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""玄玑 · 珊瑚礁保育大模型 (XuanJi Reef Conservation Model)

命名典出《尚书·舜典》「在璿玑玉衡，以齐七政」：璿玑玉衡是上古观测、
校准天象的仪器，以之齐七政——把复杂现象校准为可判读的结论，正是本模型
对珊瑚礁多源数据所做的事。

设计原则（2 核 4G 轻量服务器可跑）：
  1. 不在本机训练/加载 7B 级权重：模型能力 = 领域知识底座(RAG) + 可插拔
     生成后端(DeepSeek API / 本地规则兜底) + 工具路由 + 反馈闭环。
  2. 一切能力由数据与配置驱动：迭代只改「知识文档 / 提示词 / 评测集 / 权重阈值」，
     不改推理代码；一条命令重建索引、一条命令跑评测。
  3. 不允许幻觉：所有事实性回答必须附来源，检索空窗时如实说明。
"""
from .config import VERSION, MODEL_NAME, MODEL_NAME_EN

__version__ = VERSION
__all__ = ["VERSION", "MODEL_NAME", "MODEL_NAME_EN", "__version__"]
