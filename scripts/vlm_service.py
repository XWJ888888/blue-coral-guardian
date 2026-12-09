"""
VLM 二次判读服务（可选组件）
============================================================
给 orchestrator.py 的 HTTP 后端提供 OpenAI Chat Completions 兼容端点，
专门回答"这张珊瑚照片是健康/白化/死亡"。

为什么独立进程：
  RTX 5060 仅 8GB 显存。主推理（SegFormer+Beit+BioCLIP2）已占约 3-4GB，
  再塞 VLM 会 OOM。分成两个进程**分时复用显存**：主服务判完发现分歧，
  才调用本服务；调用完可释放。也可直接把 ORCH_VLM_URL 指向云端大模型 API。

启动：
  # 方案A：本地 vLLM（推荐，需 pip install vllm，Linux/WSL 更稳）
  python -m vllm.entrypoints.openai.api_server \
      --model Qwen/Qwen2.5-VL-3B-Instruct --port 8001 --limit-mm-per-prompt image=1

  # 方案B：本文件内用 transformers 起一个极简服务（Windows 原生可用）
  ORCH_VLM_MODEL=Qwen/Qwen2.5-VL-3B-Instruct python scripts/vlm_service.py --port 8001

  # 方案C：不启服务，编排中枢直接指向任意 OpenAI 兼容云端端点
  ORCH_VLM_BACKEND=http ORCH_VLM_URL=https://your-api/v1 ORCH_VLM_MODEL=... 

依赖（仅本服务需要）：transformers>=4.48, torch>=2.6, accelerate
未安装时本模块仍可 import；只有真正 --serve 才加载模型。
"""
from __future__ import annotations

import argparse
import base64
import io
import json
import os
import sys

SYSTEM_PROMPT = (
    "你是珊瑚礁生态专家。根据水下照片判断珊瑚白化状态，"
    "只能从 healthy / bleached / dead 中选择一个，并给出 0-1 的置信度。"
    "只输出 JSON：{\"label\": \"...\", \"confidence\": 0.0-1.0, \"reason\": \"简短依据\"}。"
    "判断要点：水下光照偏蓝、局部白边或反光不代表白化；"
    "大片连续纯白且失去原有纹理与颜色才是白化；完全裸露的白色骨架且无组织覆盖才是死亡。"
)

# 与 orchestrator.VLMReviewer._normalize 保持一致的标签别名
LABEL_ALIASES = {
    "healthy": "healthy", "健康": "healthy", "coral": "healthy",
    "bleached": "bleached", "白化": "bleached", "coral_bl": "bleached",
    "dead": "dead", "死亡": "dead",
}


def parse_json(text: str) -> dict:
    text = (text or "").strip()
    if text.startswith("```"):
        parts = text.split("```", 2)
        text = parts[1] if len(parts) > 1 else text
        if text.lower().startswith("json"):
            text = text[4:]
    s, e = text.find("{"), text.rfind("}")
    if s >= 0 and e > s:
        try:
            return json.loads(text[s:e + 1])
        except json.JSONDecodeError:
            pass
    return {}


class VLMEngine:
    """懒加载的 Qwen2.5-VL 判读引擎。"""

    def __init__(self, model_id: str | None = None, device: str = "auto"):
        self.model_id = model_id or os.environ.get(
            "ORCH_VLM_MODEL", "Qwen/Qwen2.5-VL-3B-Instruct")
        self.device = device
        self._model = None
        self._processor = None

    def load(self):
        if self._model is not None:
            return
        import torch
        from transformers import AutoProcessor, AutoModelForVision2Seq
        self._processor = AutoProcessor.from_pretrained(self.model_id)
        dtype = torch.float16 if torch.cuda.is_available() else torch.float32
        self._model = AutoModelForVision2Seq.from_pretrained(
            self.model_id, torch_dtype=dtype, device_map=self.device,
        ).eval()

    def infer(self, image_b64: str, question: str) -> dict:
        import torch
        from PIL import Image
        self.load()
        raw = base64.b64decode(image_b64)
        img = Image.open(io.BytesIO(raw)).convert("RGB")
        messages = [{
            "role": "user",
            "content": [
                {"type": "image", "image": img},
                {"type": "text", "text": question},
            ],
        }]
        prompt = self._processor.apply_chat_template(
            messages, tokenize=False, add_generation_prompt=True)
        inputs = self._processor(
            text=[prompt], images=[img], return_tensors="pt").to(self._model.device)
        with torch.no_grad():
            out = self._model.generate(**inputs, max_new_tokens=128, do_sample=False)
        reply = self._processor.batch_decode(out, skip_special_tokens=True)[0]
        data = parse_json(reply)
        label = LABEL_ALIASES.get(str(data.get("label", "")).strip().lower())
        try:
            conf = float(data.get("confidence", 0))
        except (TypeError, ValueError):
            conf = 0.0
        # 模型若没按 JSON 输出，从文本里兜底找关键词
        if label is None:
            low = reply.lower()
            for key in ("bleached", "白化", "dead", "死亡", "healthy", "健康"):
                if key in low:
                    label = LABEL_ALIASES[key]
                    conf = conf or 0.6
                    break
        return {
            "label": label,
            "confidence": max(0.0, min(1.0, conf)),
            "reason": str(data.get("reason", ""))[:200],
            "backend": "vlm-service",
            "raw": reply[:300],
        }


def make_app(engine: VLMEngine):
    """构造一个极简 ASGI 应用（只依赖标准库，不强制 fastapi）。"""
    async def app(scope, receive, send):
        if scope["type"] != "http":
            return
        path = scope.get("path", "")
        if path.endswith("/health") or path == "/health":
            body = json.dumps({"status": "ok", "model": engine.model_id,
                               "loaded": engine._model is not None}).encode()
            await send({"type": "http.response.start", "status": 200,
                        "headers": [(b"content-type", b"application/json")]})
            await send({"type": "http.response.body", "body": body})
            return
        if path.endswith("/chat/completions"):
            chunks = []
            more = True
            while more:
                msg = await receive()
                chunks.append(msg.get("body", b""))
                more = msg.get("more_body", False)
            payload = json.loads(b"".join(chunks) or b"{}")
            content = payload.get("messages", [{}])[-1].get("content", [])
            question, image_b64 = "", ""
            if isinstance(content, list):
                for part in content:
                    if part.get("type") == "text":
                        question = part.get("text", "")
                    elif part.get("type") == "image_url":
                        url = part.get("image_url", {}).get("url", "")
                        if url.startswith("data:image"):
                            image_b64 = url.split(",", 1)[-1]
            if not question:
                question = ("这张水下照片里的珊瑚是健康的、白化的还是死亡的？"
                            "只输出 JSON。")
            try:
                r = engine.infer(image_b64, question)
                text = json.dumps(r, ensure_ascii=False)
            except Exception as e:
                text = json.dumps({"label": None, "confidence": 0.0,
                                   "reason": f"VLM 推理失败：{e}"}, ensure_ascii=False)
            resp = {
                "id": "vlm-1", "object": "chat.completion", "created": 0,
                "model": engine.model_id,
                "choices": [{"index": 0, "message": {"role": "assistant", "content": text},
                             "finish_reason": "stop"}],
            }
            body = json.dumps(resp, ensure_ascii=False).encode()
            await send({"type": "http.response.start", "status": 200,
                        "headers": [(b"content-type", b"application/json")]})
            await send({"type": "http.response.body", "body": body})
            return
        await send({"type": "http.response.start", "status": 404, "headers": []})
        await send({"type": "http.response.body", "body": b"not found"})
    return app


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8001)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--model", default=None)
    args = ap.parse_args()
    try:
        import uvicorn
    except ImportError:
        print("需要 uvicorn：pip install uvicorn", file=sys.stderr)
        sys.exit(1)
    engine = VLMEngine(args.model)
    print(f"VLM 判读服务启动：http://{args.host}:{args.port}  模型={engine.model_id}")
    print("首次请求时才加载模型（显存按需占用）。")
    uvicorn.run(make_app(engine), host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
