# -*- coding: utf-8 -*-
"""云端模型调用。密钥只从环境变量读取，错误统一归一化。"""
import json
import os
import socket
import time
import urllib.error
import urllib.request

import config


class LLMError(RuntimeError):
    def __init__(self, message, kind="api_error", status=502):
        super().__init__(message)
        self.kind = kind
        self.status = status


class DeepSeekClient:
    def __init__(self, model=config.MODEL, base_url=config.BASE_URL, timeout=config.MODEL_TIMEOUT_SECONDS):
        self.model = model
        self.base_url = base_url
        self.timeout = timeout

    def chat_json(self, messages, temperature=config.TEMPERATURE, max_tokens=config.MAX_TOKENS):
        api_key = os.environ.get("DEEPSEEK_API_KEY")
        if not api_key:
            raise LLMError("未配置 DEEPSEEK_API_KEY，无法调用云端模型", "missing_key", 503)
        payload = {
            "model": self.model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "response_format": {"type": "json_object"},
        }
        request = urllib.request.Request(
            self.base_url,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json", "Authorization": "Bearer " + api_key},
        )
        started = time.perf_counter()
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                raw = response.read().decode("utf-8")
        except (TimeoutError, socket.timeout) as exc:
            raise LLMError("云端模型响应超时，请稍后重试", "timeout", 504) from exc
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:300]
            raise LLMError(f"云端接口返回 HTTP {exc.code}：{detail}", "http_error", 502) from exc
        except urllib.error.URLError as exc:
            raise LLMError(f"无法连接云端模型：{exc.reason}", "connection_error", 503) from exc
        latency_ms = round((time.perf_counter() - started) * 1000)
        try:
            body = json.loads(raw)
            content = body["choices"][0]["message"]["content"]
        except (json.JSONDecodeError, KeyError, IndexError, TypeError) as exc:
            raise LLMError("云端接口返回结构无法解析", "bad_gateway_response", 502) from exc
        return {
            "content": content,
            "model_requested": self.model,
            "model_returned": body.get("model", self.model),
            "request_id": body.get("id", ""),
            "usage": body.get("usage", {}),
            "latency_ms": latency_ms,
        }


def strip_code_fence(text):
    text = str(text or "").strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if lines:
            lines = lines[1:]
        if lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        text = "\n".join(lines).strip()
    return text
