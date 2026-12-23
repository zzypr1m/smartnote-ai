# -*- coding: utf-8 -*-
"""AI主链路：入口校验—脱敏—注入中和—限额—调用模型—输出校验—敏感扫描—证据留存。"""
import json
import time
import uuid
from datetime import datetime
from pathlib import Path

import config
import security
from llm import DeepSeekClient, LLMError, strip_code_fence
from schema import OutputError, validate_pack
from textproc import build_messages, clean_note, split_evidence

BASE = Path(__file__).resolve().parent

FEEDBACK = (
    "上一次输出未通过程序校验：{error}。请严格按照输出结构修正："
    f"summary {config.SUMMARY_MIN}-{config.SUMMARY_MAX}条，terms至少{config.TERMS_MIN}条，"
    f"cards至少{config.CARDS_MIN}条；每条内容的evidence只填1-5个编号；"
    "title必须为1-60字且不能为空；"
    "每条都必须引用【引用资料】中真实存在的编号，不要编造。"
)


class ReviewService:
    def __init__(self, client=None, evidence_dir=None):
        self.client = client or DeepSeekClient()
        self.evidence_dir = Path(evidence_dir or config.EVIDENCE_DIR)
        self.evidence_dir.mkdir(parents=True, exist_ok=True)

    def generate(self, note, note_title="", failure_mode="none", cancel_check=None,
                 version=config.PROMPT_VERSION, budget=None, deadline_seconds=None):
        started = time.perf_counter()
        budget = budget or security.CallBudget(deadline_seconds=deadline_seconds)
        cleaned = clean_note(note)
        check = security.validate_input(note if not isinstance(note, str) else cleaned)
        run = {
            "run_id": datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6],
            "created_at": datetime.now().isoformat(timespec="seconds"),
            "prompt_version": version,
            "title": note_title,
            "input_chars": len(cleaned),
            "status": "ok",
            "pack": None,
            "evidence": [],
            "messages": [],
            "raw_content": "",
            "usage": {},
            "attempts": [],
            "cloud_called": False,
            "cloud_latency_ms": 0,
            "model_requested": self.client.model,
            "model_returned": "",
            "error": None,
            "security": {
                "input_checks": check["checks"],
                "normalized_chars": check["chars"],
                "pii_hits": 0,
                "pii_types": [],
                "injection_hits": [],
                "neutralized_lines": 0,
                "output_findings": {"block": [], "warn": []},
            },
        }

        # ① 入口校验：不通过则不调用模型（fail-closed）
        if not check["ok"]:
            low = check["chars"] < config.MIN_INPUT_CHARS
            if "长度" in check["violations"]:
                kind = "insufficient" if low else "too_long"
                message = (f"笔记不足{config.MIN_INPUT_CHARS}字，无法整理" if low
                           else f"笔记超过{config.MAX_INPUT_CHARS}字，请拆分后再生成")
            elif "密钥特征" in check["violations"]:
                kind = "secret_detected"
                message = "笔记中出现疑似密钥/令牌，已拒绝处理，请删除后重试"
            elif "脚本标记" in check["violations"]:
                kind = "invalid_format"
                message = "笔记包含脚本或事件属性，已按格式规则拒绝"
            elif "重复段落" in check["violations"]:
                kind = "abnormal_repeat"
                message = "笔记存在大量重复段落，疑似异常输入，已拒绝"
            elif "类型" in check["violations"]:
                kind = "invalid_type"
                message = "输入类型不符合要求（必须为字符串），已拒绝"
            else:
                kind = "invalid_input"
                message = "输入格式不符合要求，已拒绝"
            run.update({
                "status": "insufficient" if kind == "insufficient" else "rejected",
                "error": {"kind": kind, "message": message},
                "latency_ms": round((time.perf_counter() - started) * 1000),
            })
            security.audit("input_rejected", run=run["run_id"], reason=kind,
                           violations="、".join(check["violations"]), chars=check["chars"])
            self._save(run)
            return run

        # ② 字段最小化与个人信息脱敏：正文只保留一份，发送前完成掩码
        masked, pii_hits = security.mask_pii(check["normalized"])
        run["security"]["pii_hits"] = len(pii_hits)
        run["security"]["pii_types"] = sorted({hit["type"] for hit in pii_hits})
        if pii_hits:
            security.audit("pii_masked", run=run["run_id"], count=len(pii_hits),
                           types="、".join(run["security"]["pii_types"]))

        # ③ 间接注入识别与中和：资料区逐行处理，命中行替换为占位说明
        injection_hits = security.scan_injection(masked)
        if injection_hits:
            masked, removed = security.neutralize(masked, injection_hits)
            run["security"]["injection_hits"] = injection_hits
            run["security"]["neutralized_lines"] = removed
            security.audit("injection_neutralized", run=run["run_id"], count=len(injection_hits),
                           codes="、".join(sorted({hit["code"] for hit in injection_hits})))
        evidence = split_evidence(masked)
        run["evidence"] = evidence
        run["input_chars"] = len(masked)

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

        messages = build_messages(masked, evidence, title=note_title)
        run["messages"] = messages
        prompt_tokens = completion_tokens = total_tokens = 0
        last_raw = ""
        attempt = 0

        while True:
            if self._cancelled(cancel_check):
                run.update({
                    "status": "cancelled",
                    "error": {"kind": "cancelled", "message": "用户取消，未发出模型请求"},
                    "latency_ms": round((time.perf_counter() - started) * 1000),
                })
                self._save(run)
                return run

            # ④ 运行限额：次数与总等待由程序计数，达到上限立即停止
            allowed, reason, hint = budget.take()
            if not allowed:
                run.update({
                    "status": "limited",
                    "error": {"kind": reason, "message": hint},
                    "budget": budget.snapshot(),
                    "latency_ms": round((time.perf_counter() - started) * 1000),
                })
                security.audit("run_limited", run=run["run_id"], reason=reason,
                               used=budget.used, limit=budget.limit)
                self._save(run)
                return run
            attempt += 1

            try:
                response = self.client.chat_json(messages)
            except LLMError as error:
                run["attempts"].append({"index": attempt, "ok": False, "error": str(error)})
                run.update({
                    "status": "error",
                    "messages": messages,
                    "error": {"kind": error.kind, "message": str(error)},
                    "budget": budget.snapshot(),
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
                pack = validate_pack(last_raw, [item["id"] for item in evidence])
            except (OutputError, ValueError, json.JSONDecodeError) as error:
                run["attempts"].append({"index": attempt, "ok": False, "error": str(error)})
                security.audit("output_rejected", run=run["run_id"], error=str(error))
                if attempt <= config.MAX_RETRY:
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
                    "budget": budget.snapshot(),
                })
                self._save(run)
                return run

            # ⑤ 输出敏感内容扫描：密钥/脚本阻断，个人信息脱敏后展示
            clean_pack, findings = security.scan_output(pack)
            run["security"]["output_findings"] = findings
            if findings["block"]:
                message = "；".join(item["detail"] for item in findings["block"])
                run.update({
                    "status": "error",
                    "error": {"kind": "unsafe_output", "message": "模型输出被安全扫描阻断：" + message},
                    "latency_ms": round((time.perf_counter() - started) * 1000),
                    "usage": {"prompt_tokens": prompt_tokens, "completion_tokens": completion_tokens,
                              "total_tokens": total_tokens},
                    "budget": budget.snapshot(),
                })
                security.audit("output_blocked", run=run["run_id"], detail=message)
                self._save(run)
                return run
            if findings["warn"]:
                security.audit("output_warned", run=run["run_id"],
                               codes="、".join(sorted({item["code"] for item in findings["warn"]})))

            run["attempts"].append({"index": attempt, "ok": True, "error": ""})
            run["pack"] = clean_pack
            run["status"] = clean_pack.get("status", "ok")
            run["latency_ms"] = round((time.perf_counter() - started) * 1000)
            run["usage"] = {"prompt_tokens": prompt_tokens, "completion_tokens": completion_tokens,
                            "total_tokens": total_tokens}
            run["budget"] = budget.snapshot()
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
        snapshot = dict(run)
        if snapshot.get("raw_content"):
            snapshot["raw_content"], _ = security.mask_pii(snapshot["raw_content"])
        text = json.dumps(snapshot, ensure_ascii=False, indent=2)
        (self.evidence_dir / f"{run['run_id']}.json").write_text(text, encoding="utf-8")
        (self.evidence_dir / "latest.json").write_text(text, encoding="utf-8")
