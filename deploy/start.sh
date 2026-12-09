#!/bin/bash
# 蓝珊 · 珊瑚卫士 — 容器内启动脚本
set -e

echo "[蓝珊] 启动 nginx（反向代理 80 → 8000）..."
nginx -t && nginx

echo "[蓝珊] 启动 FastAPI 推理服务（0.0.0.0:8000）..."
cd /app
exec python scripts/serve_fusion.py --host 0.0.0.0 --port 8000
