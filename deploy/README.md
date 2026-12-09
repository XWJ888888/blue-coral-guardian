# 蓝珊 · 珊瑚卫士 — 一键部署到 GPU 云服务器

> 目标：**脱离本机，任何人点一个链接即可使用完整功能**（识别 / AI 问答 / 报告）。
> 全程约 30–60 分钟，需要一台带 GPU 的云服务器（按量约 ¥1.5/时）。

---

## 0. 打包文件清单

把这三样放到服务器同一目录（例如 `/root/blue-san/`）：

```
blue-san/
├── CODE/           ← 源码（本仓库，含 README/训练好的探针/前端）
├── MODELS/         ← 底座大模型权重（见第 2 步，约 2.5GB）
└── deploy/         ← 本目录（Dockerfile / compose / nginx / 脚本）
```

本地已提供打包脚本 `CODE/scripts/make_delivery_package.py`，可一键生成这个结构。

---

## 1. 买一台 GPU 云服务器（任选）

| 平台 | 配置 | 价格参考 |
|---|---|---|
| AutoDL | RTX 4060 / 3060，16GB 显存 | 约 ¥1.5/时，按量付费 |
| 腾讯云 GN4 | 1×T4 / 8GB | 约 ¥3/时 |
| 阿里云 gn6i | 1×T4 | 约 ¥3/时 |

系统选 **Ubuntu 22.04 + CUDA 12.1**，开机后 SSH 登录。

---

## 2. 上传代码 + 下载模型权重

```bash
# 2.1 上传源码（本地终端执行，替换 IP）
scp -r CODE root@你的服务器IP:/root/blue-san/
scp -r deploy root@你的服务器IP:/root/blue-san/

# 2.2 SSH 登录后，下载底座模型权重到 MODELS/（约 2.5GB）
cd /root/blue-san
mkdir -p MODELS
# 方式A：如果本地已有 MODELS/，直接 scp 上传（最快）
#   scp -r MODELS root@服务器IP:/root/blue-san/
# 方式B：用项目自带脚本在服务器上下载（需 hf-mirror）
cd CODE
python scripts/fetch_bioclip_visual.py      # BioCLIP 视觉塔
python scripts/cache_noaa.py                # NOAA 气候数据
```

> 权重清单与来源见主 README「模型清单」，共 5 个底座模型。**必须校验权重**（项目内置非有限值 + 全零张量自检）。

---

## 3. 安装 Docker + NVIDIA 容器工具包

```bash
curl -fsSL https://get.docker.com | sh
# NVIDIA Container Toolkit（让容器能用到 GPU）
curl -fsSL https://nvidia.github.io/libnvidia-container/gpgkey | gpg --dearmor -o /usr/share/keyrings/nvidia-container-toolkit-keyring.gpg
curl -s -L https://nvidia.github.io/libnvidia-container/stable/deb/nvidia-container-toolkit.list | \
  sed 's#deb https://#deb [signed-by=/usr/share/keyrings/nvidia-container-toolkit-keyring.gpg] https://#g' \
  > /etc/apt/sources.list.d/nvidia-container-toolkit.list
apt-get update && apt-get install -y nvidia-container-toolkit
nvidia-ctk runtime configure --runtime=docker
systemctl restart docker

# 验证 GPU 直通成功（应看到显卡型号）
docker run --rm --gpus all nvidia/cuda:12.1.0-base-ubuntu22.04 nvidia-smi
```

---

## 4. 启动服务

```bash
cd /root/blue-san
docker compose -f deploy/docker-compose.yml up -d --build
```

等待约 1–2 分钟（首次构建 + 模型预热），验证：

```bash
curl http://服务器IP/health        # 返回模型状态
curl http://服务器IP/warmup        # {"state":"ready"} 即就绪
```

打开 `http://服务器IP/` 就是蓝珊 APP。此时**任何人有这个 IP 都能用完整功能**。

---

## 5. （可选但推荐）绑定域名 + HTTPS

给链接一个好记的名字，并启用浏览器定位/摄像头能力（需 HTTPS）。

1. 买域名并解析到服务器 IP；国内服务器需 **ICP 备案**（约 2 周）。
2. 申请免费证书（Let's Encrypt）：

```bash
apt-get install -y certbot
certbot certonly --standalone -d app.你的域名.cn
mkdir -p deploy/certs
cp /etc/letsencrypt/live/app.你的域名.cn/fullchain.pem deploy/certs/cert.pem
cp /etc/letsencrypt/live/app.你的域名.cn/privkey.pem   deploy/certs/key.pem
```

3. 在 `deploy/nginx/default.conf` 增加 443 段落，并在 `docker-compose.yml` 里取消 `443:443` 注释、挂载 `./deploy/certs:/etc/nginx/certs:ro`。
4. 前端 `CODE/web/mp/utils/config.js` 的 `API_BASE` 改成 `https://app.你的域名.cn`，重新构建镜像。

最终分享链接：`https://app.你的域名.cn/`

---

## 6. 验证完整功能（部署后自检清单）

| 检查项 | 方法 | 预期 |
|---|---|---|
| 页面打开 | 浏览器访问链接 | 蓝珊 APP 正常渲染 |
| 识别 | 上传一张珊瑚照片 | 2 秒内出覆盖率/白化/种级 |
| AI 问答 | 问「珊瑚白化是什么原因」 | 秒级回答 + 来源 |
| 带图对话 | 上传图片并提问 | 图片随问题发送 |
| 报告下载 | 识别后点「中文报告」 | 打开中英 HTML/PDF |
| GPU 生效 | `docker stats` 看 GPU 占用 | 推理时 GPU 有负载 |

---

## 7. 运维

```bash
docker compose -f deploy/docker-compose.yml logs -f     # 看日志
docker compose -f deploy/docker-compose.yml restart     # 重启（约 20s 预热）
docker compose -f deploy/docker-compose.yml down        # 停止
```

模型更新：替换挂载的 `MODELS/` 目录后重启容器即可，不用重新构建镜像。

---

## 8. 成本参考

| 项 | 方案 | 月成本 |
|---|---|---|
| GPU 服务器（低频演示） | AutoDL 按量 RTX 4060 | ¥1.5/时，用多少付多少 |
| GPU 服务器（7×24） | 腾讯云 GN4 / 阿里云 gn6i | ¥1500–3000/月 |
| 域名 + 证书 | .cn 域名 + Let's Encrypt | 约 ¥50/年 + 免费 |

---

*所有配置均来自本机实测环境（Ubuntu + CUDA 12.1 + PyTorch 2.4），可直接执行。遇到问题看 `CODE/README.md` 与 `部署指南.md`。*
