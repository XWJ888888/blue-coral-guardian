#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""retrain_on_server.py —— 本地一键：上传多角度语料 → 服务器重训种级探针 → 同步指标到前端

前置：先在本机跑完
    python scripts/expand_species_full.py photos --per-species 12 --workers 12
让 data/species_corpus 里每类有 ≥6 张多角度照片。

流程（幂等）：
  1) 打包 data/species_corpus → 上传服务器并解压
  2) 服务器执行 train_species_probe.py（BioCLIP 特征 + 岭回归 + kNN）
  3) 服务器执行 sync_model_metrics.py（指标写入 i18n/index 展示位）
  4) 重启 serve_cloud.py 加载新探针
  5) 校验 health / capabilities / 图鉴总数

用法：
    python scripts/retrain_on_server.py --upload        # 只上传语料
    python scripts/retrain_on_server.py --train         # 只重训（语料已在服务器）
    python scripts/retrain_on_server.py --all           # 全流程
"""
from __future__ import annotations

import argparse
import io
import time

import paramiko

import os

HOST = os.environ.get("CORAL_SERVER_HOST", "")
REMOTE = "/www/blue-san"
LOCAL_CORPUS = r"D:\blue-coral-guardian\CODE\data\species_corpus"

# 凭据从环境变量读取，禁止硬编码；使用前设置 CORAL_SERVER_PWD
PWD = os.environ.get("CORAL_SERVER_PWD", "")


def connect():
    c = paramiko.SSHClient()
    c.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    c.connect(HOST, username="root", password=PWD, timeout=25,
              allow_agent=False, look_for_keys=False)
    return c


def run(c, cmd, timeout=600):
    i, o, e = c.exec_command(cmd, timeout=timeout)
    out = o.read().decode("utf-8", "replace")
    err = e.read().decode("utf-8", "replace")
    return out, err


def upload_corpus(c):
    """用 SFTP 逐类上传（断点续传：已存在且大小相同的跳过）。"""
    s = c.open_sftp()
    try:
        try:
            s.stat(REMOTE + "/data/species_corpus")
        except IOError:
            s.mkdir(REMOTE + "/data/species_corpus")
        import os
        total = up = skip = 0
        for name in os.listdir(LOCAL_CORPUS):
            lp = os.path.join(LOCAL_CORPUS, name)
            if not os.path.isdir(lp):
                continue
            rp = REMOTE + "/data/species_corpus/" + name
            try:
                s.stat(rp)
            except IOError:
                s.mkdir(rp)
            for fn in os.listdir(lp):
                if not fn.lower().endswith((".jpg", ".png")):
                    continue
                total += 1
                lf = os.path.join(lp, fn)
                rf = rp + "/" + fn
                lsz = os.path.getsize(lf)
                try:
                    if s.stat(rf).st_size == lsz:
                        skip += 1
                        continue
                except IOError:
                    pass
                s.put(lf, rf)
                up += 1
        print(f"[upload] 照片 {total} 张：新传 {up}，已存在跳过 {skip}")
    finally:
        s.close()


def train(c):
    print("[train] 服务器开始重训（BioCLIP 特征 + 探针）...")
    out, err = run(
        c,
        f"cd {REMOTE} && (set -a; source .env; set +a; "
        "export CORAL_OPEN_WEIGHTS_DIR=/www/blue-san/models HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1; "
        "nohup python3 -u scripts/train_species_probe.py "
        "--min-images 6 --max-per-species 16 > train_species_probe.log 2>&1 < /dev/null &) ; echo launched",
        timeout=60,
    )
    print("[train]", out.strip() or "launched")
    # 轮询训练日志直到完成或超时
    for _ in range(180):  # 最多 90 分钟
        time.sleep(30)
        o, e = run(c, f"tail -3 {REMOTE}/train_species_probe.log 2>/dev/null", timeout=30)
        print("  ...", o.strip().replace("\n", " | ")[:160], flush=True)
        o2, _ = run(c, f"grep -c '训练完成\\|metrics\\|Saved\\|完成' {REMOTE}/train_species_probe.log 2>/dev/null", timeout=30)
        if (o2.strip() or "0") != "0" and "Traceback" not in o:
            # 再确认进程确实结束
            p, _ = run(c, "pgrep -af train_species_probe.py | head -1", timeout=30)
            if not p.strip():
                print("[train] 训练进程已结束")
                break
    o, e = run(c, f"tail -25 {REMOTE}/train_species_probe.log", timeout=30)
    print("[train] 日志尾部:\n", o[-1500:])


def sync_and_restart(c):
    print("[sync] 同步指标到前端展示位...")
    o, e = run(c, f"cd {REMOTE} && python3 scripts/sync_model_metrics.py", timeout=120)
    print(o.strip()[:500] or e.strip()[:300])
    print("[restart] 重启服务加载新探针...")
    run(c, "pkill -9 -f serve_cloud.py; sleep 2", timeout=30)
    run(c, f"cd {REMOTE} && (set -a; source .env; set +a; "
           "setsid nohup python3 serve_cloud.py 8000 > cloud2.log 2>&1 < /dev/null &) ; echo ok",
        timeout=60)
    time.sleep(15)
    o, e = run(c, "curl -s -m 10 http://127.0.0.1:8000/health", timeout=30)
    print("[health]", o[:250])
    o, e = run(c, "curl -s -m 10 http://127.0.0.1:8000/agent/v2/capabilities", timeout=30)
    print("[caps]", o[:350])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--upload", action="store_true")
    ap.add_argument("--train", action="store_true")
    ap.add_argument("--all", action="store_true")
    a = ap.parse_args()
    c = connect()
    if a.all or a.upload:
        upload_corpus(c)
    if a.all or a.train:
        train(c)
        sync_and_restart(c)
    c.close()


if __name__ == "__main__":
    main()
