#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
智能管护 Agent —— 后端能力层（不触碰 APP 前端）
==================================================
本包把「识别」升级为「感知 → 规划 → 工具调度 → 研判 → 反思 → 闭环」的
Agent 服务层，通过 `/agent/v2/*` 接口供既有 APP 的 AI 识别模块调用：

    perception.py   ① 感知接入与预处理（图片/视频抽帧/传感器时序 → 标准化多模态数据）
    memory.py       ② 任务规划支撑：长时记忆池（历史研判/热胁迫台账/复核/告警/断点）
    planner.py      ② 任务规划器（子任务 DAG、依赖顺序、中断续跑）
    tools.py        ③ 工具注册表（模型/国标/气候/优先级/告警/报告）+ 超时重试与异常分流
    knowledge.py    ④ RAG 领域知识库（国标条款、监测规范、区域气候）→ 结论可溯源
    species_id.py   ⑤ 属 → 种的识别增强（BioCLIP 种级候选 + 区域先验）
    reflection.py   ⑩ 校验与自反思（完整性/置信度/打分逻辑/历史基线对比 → 样本库）
    runtime.py      编排执行：一次研判的完整生命周期 + 轨迹
    api.py          ⑪ 接口适配层（FastAPI Router，输出兼容原接口字段）

设计约束（按需求原文）：
  · 不替换原有白化模型权重，工具直接调用既有模型；
  · APP 原有页面/菜单/交互不变，新能力只作为「新增字段 + 新增后台接口」；
  · 缺数据不猜：坐标未绑定点位 → 明确降级，不输出区域预测与优先级。
"""
from __future__ import annotations

__all__ = ["config", "perception", "memory", "planner", "tools",
           "knowledge", "reflection", "runtime", "api"]
__version__ = "1.0.0"
