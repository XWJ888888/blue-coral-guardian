# -*- coding: utf-8 -*-
"""跨模块共享的全局推理锁。

GPU 常驻模型已占显存 ~90%，/analyze、/agent/v2/chat（带图）与启动预热
三条路径都会跑 GPU 推理，必须串行，否则并发请求会 OOM。
所有同步推理调用方一律 `with INFER_LOCK:` 包住。
"""
import threading

INFER_LOCK = threading.Lock()
