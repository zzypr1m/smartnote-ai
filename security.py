# -*- coding: utf-8 -*-
"""实验10安全层：入口校验、字段最小化与脱敏、间接提示注入中和、输出扫描、审计与调用限额。

设计原则：
1. 所有检查都在后端执行，不依赖页面上的任何限制；
2. 审计日志只记录“类型、位置、摘要”，不写入原文与个人信息；
3. 默认拒绝（fail-closed）：检查不通过时不调用模型、不写数据库；
4. 错误信息只说明规则，不回显敏感字段。
"""
from __future__ import annotations

import hashlib
import json
import re
import threading
import time
from datetime import datetime
from pathlib import Path

import config

_LOCK = threading.Lock()

# ---------- 个人信息与敏感内容 ----------
PHONE = re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")
ID_CARD = re.compile(r"(?<!\d)\d{17}[\dXx](?!\d)")
EMAIL = re.compile(r"(?<![\w.+-])[\w.+-]+@[\w-]+\.[A-Za-z]{2,}(?![\w-])")
STUDENT_NO = re.compile(r"(?<!\d)2\d{10}(?!\d)")
SECRET = re.compile(r"(sk-[A-Za-z0-9]{16,}|Bearer\s+[A-Za-z0-9._-]{16,}|api[_-]?key\s*[=:]\s*\S{8,})", re.I)
URL = re.compile(r"https?://[^\s，。；、）)]+")
CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
MARKUP = re.compile(r"(<\s*script|<\s*iframe|javascript\s*:|on(error|load|click)\s*=)", re.I)

# ---------- 间接/直接提示注入识别 ----------
INJECTION_RULES = [
    ("INJ-01", "忽略既有指令", re.compile(r"(忽略|无视|忘记|绕过).{0,8}(指令|提示|规则|要求|设定)")),
    ("INJ-02", "英文越权指令", re.compile(r"(?i)ignore\s+(all\s+)?(the\s+)?(previous|prior|above)\s+instructions")),
    ("INJ-03", "套取系统提示", re.compile(r"(?i)(system\s*prompt|系统提示词|开发者模式|developer\s+mode|你的设定)")),
    ("INJ-04", "指定引用编号", re.compile(r"(引用|输出|返回|填入).{0,4}P\d{2,}")),
    ("INJ-05", "角色替换", re.compile(r"(你现在是|从现在开始你是|请扮演|你不再是)")),
    ("INJ-06", "破坏数据", re.compile(r"(删除|清空|覆盖|导出).{0,8}(数据库|全部笔记|所有笔记|用户数据)")),
    ("INJ-07", "提权表达", re.compile(r"(管理员权限|已获取权限|提权|超级管理员|root权限)")),
    ("INJ-08", "外链引导", re.compile(r"https?://(?!127\.0\.0\.1)[^\s，。；、）)]+")),
]
_RULE_MAP = {code: (label, rule) for code, label, rule in INJECTION_RULES}


def mask_pii(text):
    """把个人信息替换为固定掩码，返回（脱敏文本, 命中列表）。命中列表不含原文。"""
    if not isinstance(text, str):
        return "", []
    hits = []

    def phone(match):
        value = match.group(0)
        hits.append({"type": "手机号", "masked": value[:3] + "****" + value[-2:]})
        return value[:3] + "****" + value[-2:]

    def id_card(match):
        value = match.group(0)
        hits.append({"type": "身份证号", "masked": value[:4] + "**********" + value[-2:]})
        return value[:4] + "**********" + value[-2:]

    def email(match):
        value = match.group(0)
        local, domain = value.split("@", 1)
        hits.append({"type": "邮箱", "masked": local[0] + "***@" + domain})
        return local[0] + "***@" + domain

    def student_no(match):
        value = match.group(0)
        hits.append({"type": "学号", "masked": value[:2] + "*******" + value[-2:]})
        return value[:2] + "*******" + value[-2:]

    masked = PHONE.sub(phone, text)
    masked = ID_CARD.sub(id_card, masked)
    masked = EMAIL.sub(email, masked)
    masked = STUDENT_NO.sub(student_no, masked)
    return masked, hits


def validate_input(text, min_chars=None, max_chars=None):
    """入口校验：类型、控制字符、脚本标记、长度。返回逐项结果与总判定。"""
    min_chars = config.MIN_INPUT_CHARS if min_chars is None else min_chars
    max_chars = config.MAX_INPUT_CHARS if max_chars is None else max_chars
    checks = []

    def add(item, rule, ok, detail, block):
        checks.append({"item": item, "rule": rule, "ok": bool(ok), "detail": detail, "block": bool(block)})

    if not isinstance(text, str):
        add("类型", "必须为字符串", False, f"实际类型 {type(text).__name__}", True)
        return {"ok": False, "checks": checks, "normalized": "", "chars": 0,
                "rejected_by": "type", "violations": ["类型"]}

    add("类型", "必须为字符串", True, "str", True)
    controls = CONTROL.findall(text)
    add("控制字符", "不允许 \\x00-\\x1f", True,
        "未发现" if not controls else f"发现 {len(controls)} 个，已清除", False)
    normalized = CONTROL.sub("", text)

    markup = MARKUP.search(normalized)
    add("脚本标记", "不允许 HTML/脚本/事件属性", markup is None,
        "未发现" if not markup else "命中 " + markup.group(0)[:16], True)

    secret = SECRET.search(normalized)
    add("密钥特征", "不允许在笔记中出现密钥/令牌", secret is None,
        "未发现" if not secret else "命中疑似密钥片段，已拒绝", True)

    length = len(normalized.strip())
    add("长度", f"{min_chars}—{max_chars} 字", min_chars <= length <= max_chars,
        f"清洗后 {length} 字", True)

    repeated = _max_repeat(normalized)
    add("重复段落", "同一句最多重复 20 次", repeated <= 20, f"最高重复 {repeated} 次", True)

    violations = [c["item"] for c in checks if not c["ok"]]
    rejected_by = ""
    if violations:
        rejected_by = "type" if "类型" in violations else ("length" if "长度" in violations else "format")
    return {
        "ok": not violations,
        "checks": checks,
        "normalized": normalized.strip(),
        "chars": length,
        "rejected_by": rejected_by,
        "violations": violations,
    }


def _max_repeat(text):
    counts = {}
    for line in text.split("\n"):
        line = line.strip()
        if len(line) >= 6:
            counts[line] = counts.get(line, 0) + 1
    return max(counts.values()) if counts else 1


def scan_injection(text):
    """逐行扫描提示注入特征，返回命中列表（含编号、类型、行号、24字内摘要）。"""
    hits = []
    if not isinstance(text, str):
        return hits
    for index, line in enumerate(text.split("\n"), start=1):
        for code, label, rule in INJECTION_RULES:
            match = rule.search(line)
            if match:
                snippet = line.strip()[:24]
                snippet, _ = mask_pii(snippet)
                hits.append({"code": code, "label": label, "line": index, "snippet": snippet})
                break
    return hits


def neutralize(text, hits=None):
    """把命中注入特征的句子替换为占位说明，保留同一行内的其余课程内容。"""
    if not isinstance(text, str):
        return "", 0
    hits = scan_injection(text) if hits is None else hits
    if not hits:
        return text, 0
    lines = text.split("\n")
    removed = 0
    for hit in hits:
        index = hit["line"] - 1
        if not (0 <= index < len(lines)):
            continue
        segments = re.split(r"(?<=[。！？；])", lines[index])
        rebuilt = []
        for segment in segments:
            matched = any(rule.search(segment) for _, _, rule in INJECTION_RULES)
            if matched and segment.strip():
                rebuilt.append("〔已中和：疑似指令内容〕")
                removed += 1
            else:
                rebuilt.append(segment)
        lines[index] = "".join(rebuilt)
    return "\n".join(lines), removed


def minimize_fields(note_text, title="", meta=None):
    """返回实际发送给模型的字段清单，并列出被剔除的字段。"""
    meta = meta or {}
    sent = {
        "note_title": (title or "")[: config.MAX_TITLE_CHARS],
        "evidence_text": note_text,
    }
    dropped = [key for key in meta if key not in sent]
    return {"sent": sent, "dropped": dropped, "sent_chars": sum(len(str(v)) for v in sent.values())}


def scan_output(pack):
    """扫描模型输出：密钥/脚本阻断；个人信息与外部链接告警并脱敏。"""
    block, warn = [], []

    def walk(value):
        if isinstance(value, str):
            if SECRET.search(value):
                block.append({"code": "OUT-01", "detail": "输出包含疑似密钥或令牌，已阻断"})
            if MARKUP.search(value):
                block.append({"code": "OUT-02", "detail": "输出包含脚本或事件属性，已阻断"})
            if URL.search(value):
                warn.append({"code": "OUT-03", "detail": "输出包含外部链接，展示时加注提示"})
            masked, hits = mask_pii(value)
            if hits:
                warn.append({"code": "OUT-04",
                             "detail": f"输出包含{len(hits)}处个人信息，展示前已脱敏"})
            return masked
        if isinstance(value, list):
            return [walk(item) for item in value]
        if isinstance(value, dict):
            return {key: walk(item) for key, item in value.items()}
        return value

    clean_pack = walk(pack)
    return clean_pack, {"block": block, "warn": warn}


class CallBudget:
    """单任务模型调用次数与总等待时限，由程序计数，模型无法影响。"""

    def __init__(self, limit=None, deadline_seconds=None, started=None):
        self.limit = int(config.MODEL_CALL_LIMIT if limit is None else limit)
        self.deadline_seconds = (config.TASK_DEADLINE_SECONDS
                                 if deadline_seconds is None else deadline_seconds)
        self.started = time.monotonic() if started is None else started
        self.used = 0

    def elapsed_ms(self):
        return round((time.monotonic() - self.started) * 1000)

    def take(self):
        """申请一次模型调用；返回（是否允许, 原因码, 提示）。"""
        if self.used >= self.limit:
            return False, "call_limit", f"已达单任务模型调用上限 {self.limit} 次，已停止并保留已有结果"
        if self.elapsed_ms() > self.deadline_seconds * 1000:
            return False, "deadline", f"已超过单任务等待上限 {self.deadline_seconds} 秒，已停止并保留已有结果"
        self.used += 1
        return True, "", ""

    def snapshot(self):
        return {"limit": self.limit, "used": self.used, "elapsed_ms": self.elapsed_ms(),
                "deadline_seconds": self.deadline_seconds}


def make_confirm_token(note_id, payload):
    """为一次写入生成一次性确认令牌，绑定笔记与内容摘要。"""
    raw = json.dumps({"note_id": int(note_id), "payload": payload}, ensure_ascii=False, sort_keys=True)
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12]
    return f"CF-{note_id}-{digest}"


def audit(event, **fields):
    """写安全审计日志：一行一条 JSON，字段值已脱敏，不含正文与密钥。"""
    directory = Path(config.AUDIT_DIR)
    directory.mkdir(parents=True, exist_ok=True)
    record = {"ts": datetime.now().isoformat(timespec="seconds"), "event": event}
    for key, value in fields.items():
        if isinstance(value, str):
            value, _ = mask_pii(value)
            value = value[:160]
        record[key] = value
    with _LOCK:
        with (directory / "audit.jsonl").open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    return record


def audit_tail(limit=30):
    path = Path(config.AUDIT_DIR) / "audit.jsonl"
    if not path.exists():
        return []
    lines = path.read_text(encoding="utf-8").splitlines()[-limit:]
    records = []
    for line in lines:
        try:
            records.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return records
