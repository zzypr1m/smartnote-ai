# -*- coding: utf-8 -*-
"""AI主链路：清洗—等待—调用模型—解析校验—有限修正—保存证据。"""
import json
import time
import uuid
from datetime import datetime
from pathlib import Path

import config
from llm import DeepSeekClient, LLMError, strip_code_fence
from schema import OutputError, validate_pack
from textproc import build_messages, clean_note, split_evidence

BASE = Path(__file__).resolve().parent

FEEDBACK = (
    "上一次输出未通过程序校验：{error}。请严格按照输出结构修正："
    f"summary {config.SUMMARY_MIN}-{config.SUMMARY_MAX}条，terms至少{config.TERMS_MIN}条，"
    f"cards至少{config.CARDS_MIN}条；每条内容的evidence只填1-5个编号；"
    "title必须为1-60字且不能为空；"
    "每条都必须引用【证据片段】中真实存在的编号，不要编造。"
)


class ReviewService:
    def __init__(self, client=None, evidence_dir=None):
        self.client = client or DeepSeekClient()
        self.evidence_dir = Path(evidence_dir or config.EVIDENCE_DIR)
        self.evidence_dir.mkdir(parents=True, exist_ok=True)

    def generate(self, note, note_title="", failure_mode="none", cancel_check=None, version=config.PROMPT_VERSION):
        started = time.perf_counter()
        cleaned = clean_note(note)
        evidence = split_evidence(cleaned)
        evidence_ids = [item["id"] for item in evidence]
        run = {
            "run_id": datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6],
            "created_at": datetime.now().isoformat(timespec="seconds"),
            "prompt_version": version,
            "title": note_title,
            "input_chars": len(cleaned),
            "status": "ok",
            "pack": None,
            "evidence": evidence,
            "messages": [],
            "raw_content": "",
            "usage": {},
            "attempts": [],
            "cloud_called": False,
            "cloud_latency_ms": 0,
            "model_requested": self.client.model,
            "model_returned": "",
            "error": None,
        }

        if len(cleaned) < config.MIN_INPUT_CHARS:
            run.update({
                "status": "insufficient",
                "error": {"kind": "insufficient", "message": f"笔记不足{config.MIN_INPUT_CHARS}字，无法整理"},
                "latency_ms": round((time.perf_counter() - started) * 1000),
            })
            self._save(run)
            return run

        if len(cleaned) > config.MAX_INPUT_CHARS:
            run.update({
                "status": "rejected",
                "error": {"kind": "too_long",
                          "message": f"笔记超过{config.MAX_INPUT_CHARS}字，请拆分后再生成"},
                "latency_ms": round((time.perf_counter() - started) * 1000),
            })
            self._save(run)
            return run

        if failure_mode == "timeout":
            self._wait(config.TIMEOUT_SIMULATION_SECONDS, cancel_check)
            run.update({
                "status": "cancelled" if self._cancelled(cancel_check) else "error",
                "error": {"kind": "timeout", "message": "模型服务无响应，已超过等待上限（演示：模拟AI不可用）"},
                "latency_ms": round((time.perf_counter() - started) * 1000),
            })
            self._save(run)
            return run

        if failure_mode == "slow" and self._wait(config.SLOW_SIMULATION_SECONDS, cancel_check):
            run.update({
                "status": "cancelled",
                "error": {"kind": "cancelled", "message": "用户取消，已停止后续模型调用"},
                "latency_ms": round((time.perf_counter() - started) * 1000),
            })
            self._save(run)
            return run

        messages = build_messages(cleaned, evidence)
        max_attempts = 1 + config.MAX_RETRY
        prompt_tokens = completion_tokens = total_tokens = 0
        last_raw = ""

        for attempt in range(1, max_attempts + 1):
            if self._cancelled(cancel_check):
                run.update({
                    "status": "cancelled",
                    "error": {"kind": "cancelled", "message": "用户取消，未发出模型请求"},
                    "latency_ms": round((time.perf_counter() - started) * 1000),
                })
                self._save(run)
                return run
            try:
                response = self.client.chat_json(messages)
            except LLMError as error:
                run["attempts"].append({"index": attempt, "ok": False, "error": str(error)})
                run.update({
                    "status": "error",
                    "messages": messages,
                    "error": {"kind": error.kind, "message": str(error)},
                    "latency_ms": round((time.perf_counter() - started) * 1000),
                })
                self._save(run)
                return run

            usage = response.get("usage") or {}
            prompt_tokens += usage.get("prompt_tokens", 0) or 0
            completion_tokens += usage.get("completion_tokens", 0) or 0
            total_tokens += usage.get("total_tokens", 0) or 0
            run["cloud_called"] = True
            run["cloud_latency_ms"] += response.get("latency_ms", 0)
            run["model_returned"] = response.get("model_returned", "")
            run["request_id"] = response.get("request_id", "")
            last_raw = response["content"]
            run["raw_content"] = last_raw
            run["messages"] = messages

            try:
                pack = validate_pack(last_raw, evidence_ids)
            except (OutputError, ValueError, json.JSONDecodeError) as error:
                run["attempts"].append({"index": attempt, "ok": False, "error": str(error)})
                if attempt < max_attempts:
                    messages = messages + [
                        {"role": "assistant", "content": last_raw},
                        {"role": "user", "content": FEEDBACK.format(error=error)},
                    ]
                    continue
                run.update({
                    "status": "error",
                    "error": {"kind": "invalid_output", "message": f"模型输出未通过校验：{error}"},
                    "latency_ms": round((time.perf_counter() - started) * 1000),
                    "usage": {"prompt_tokens": prompt_tokens, "completion_tokens": completion_tokens,
                              "total_tokens": total_tokens},
                })
                self._save(run)
                return run

            run["attempts"].append({"index": attempt, "ok": True, "error": ""})
            run["pack"] = pack
            run["status"] = pack.get("status", "ok")
            run["latency_ms"] = round((time.perf_counter() - started) * 1000)
            run["usage"] = {"prompt_tokens": prompt_tokens, "completion_tokens": completion_tokens,
                            "total_tokens": total_tokens}
            self._save(run)
            return run

    @staticmethod
    def _cancelled(cancel_check):
        return bool(cancel_check and cancel_check())

    def _wait(self, seconds, cancel_check):
        deadline = time.perf_counter() + seconds
        while time.perf_counter() < deadline:
            if self._cancelled(cancel_check):
                return True
            time.sleep(0.1)
        return self._cancelled(cancel_check)

    def _save(self, run):
        text = json.dumps(run, ensure_ascii=False, indent=2)
        (self.evidence_dir / f"{run['run_id']}.json").write_text(text, encoding="utf-8")
        (self.evidence_dir / "latest.json").write_text(text, encoding="utf-8")
