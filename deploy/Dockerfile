# ============ 蓝珊 · 珊瑚卫士 — GPU 推理服务镜像 ============
# 基础镜像自带 PyTorch + CUDA 12.1 + cuDNN（NVIDIA 官方，稳定）
FROM pytorch/pytorch:2.4.1-cuda12.1-cudnn9-runtime

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HF_HOME=/app/hf \
    CORAL_BLEACH_TRAINED_DIR=/app/MODELS/noaa-bleach-trained \
    TZ=Asia/Shanghai

WORKDIR /app

# ---- 系统依赖（nginx 前置 + 字体，中英报告 PDF 需要中文字体）----
RUN apt-get update -qq && apt-get install -y -qq --no-install-recommends \
        nginx fonts-noto-cjk fonts-wqy-zenhei curl ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# ---- Python 依赖（版本以本机实测为准；GPU 版 torch 用镜像自带的，不重复装）----
COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt \
        -i https://pypi.tuna.tsinghua.edu.cn/simple

# ---- 源码（不含大模型权重；权重通过卷挂载 / 启动脚本下载，见 README）----
COPY CODE/ /app/
COPY deploy/nginx/default.conf /etc/nginx/sites-available/default

# ---- 启动脚本：先预热模型，再同时拉起 nginx(443) 与 FastAPI(8000) ----
COPY deploy/start.sh /app/start.sh
RUN chmod +x /app/start.sh

EXPOSE 80 443 8000

CMD ["/app/start.sh"]
