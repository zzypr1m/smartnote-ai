# -*- coding: utf-8 -*-
"""任务状态机与持久化：queued→running→succeeded/failed/cancelled。"""
import json
import re
import sqlite3
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path

from pydantic import ValidationError

import config
import security
from fallback import rule_pack
from pipeline import ReviewService
from schema import ReviewPack
from textproc import clean_note, split_evidence

ACTIVE_STATUS = ("queued", "running")
TERMINAL_STATUS = ("succeeded", "failed", "cancelled")
EVIDENCE_ID = re.compile(r"^P\d+$")


def _now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def validate_pack_payload(payload):
    """人工编辑保存前的后端校验：结构、条数和证据编号格式。"""
    if not isinstance(payload, dict):
        raise ValueError("复习包必须是JSON对象")
    try:
        pack = ReviewPack.model_validate(payload)
    except ValidationError as error:
        first = error.errors()[0]
        raise ValueError(f"字段{'.'.join(str(item) for item in first['loc'])}不符合要求：{first['msg']}")
    if pack.status != "ok":
        raise ValueError("保存的复习包状态必须为ok")
    if not config.SUMMARY_MIN <= len(pack.summary) <= config.SUMMARY_MAX:
        raise ValueError(f"摘要应为{config.SUMMARY_MIN}-{config.SUMMARY_MAX}条")
    if len(pack.terms) < config.TERMS_MIN or len(pack.cards) < config.CARDS_MIN:
        raise ValueError(f"术语至少{config.TERMS_MIN}条、卡片至少{config.CARDS_MIN}条")
    for item in list(pack.summary) + list(pack.terms) + list(pack.cards):
        if not all(EVIDENCE_ID.match(evidence) for evidence in item.evidence):
            raise ValueError("证据编号格式应为P1、P2…")
    return pack.model_dump()


class TaskManager:
    """所有任务写入SQLite，进程内线程池执行；重启后状态仍可查询。"""

    def __init__(self, db_path=None, service=None):
        self.db_path = str(db_path or config.DB_PATH)
        self.service = service or ReviewService()
        self._executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="ai-task")
        self._lock = threading.Lock()
        self.init_db()
        self.cleanup(config.TASK_RETENTION_DAYS)

    def connect(self):
        conn = sqlite3.connect(self.db_path, timeout=10)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    def init_db(self):
        conn = self.connect()
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS ai_tasks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                task_no TEXT NOT NULL UNIQUE,
                note_id INTEGER NOT NULL,
                note_version TEXT NOT NULL,
                note_title TEXT NOT NULL,
                note_text TEXT NOT NULL,
                prompt_version TEXT NOT NULL DEFAULT 'v2',
                status TEXT NOT NULL DEFAULT 'queued',
                cancel_requested INTEGER NOT NULL DEFAULT 0,
                result_json TEXT,
                error_kind TEXT,
                error_message TEXT,
                simulate TEXT NOT NULL DEFAULT 'none',
                created_at TEXT NOT NULL,
                started_at TEXT,
                finished_at TEXT,
                updated_at TEXT NOT NULL,
                FOREIGN KEY (note_id) REFERENCES notes(id) ON DELETE CASCADE
            );
            CREATE TABLE IF NOT EXISTS review_packs (
                note_id INTEGER PRIMARY KEY,
                task_no TEXT,
                payload TEXT NOT NULL,
                source TEXT NOT NULL DEFAULT 'ai',
                edited INTEGER NOT NULL DEFAULT 0,
                updated_at TEXT NOT NULL,
                FOREIGN KEY (note_id) REFERENCES notes(id) ON DELETE CASCADE
            );
            CREATE INDEX IF NOT EXISTS idx_ai_tasks_note ON ai_tasks(note_id, id DESC);
            """
        )
        conn.commit()
        conn.close()

    # ---------- 查询 ----------
    def _task_row(self, task_no):
        conn = self.connect()
        row = conn.execute("SELECT * FROM ai_tasks WHERE task_no=?", (task_no,)).fetchone()
        conn.close()
        return row

    def _note(self, note_id):
        conn = self.connect()
        row = conn.execute(
            "SELECT n.id, n.title, n.content, n.updated_at, c.name AS course_name "
            "FROM notes n JOIN courses c ON c.id=n.course_id WHERE n.id=?",
            (note_id,),
        ).fetchone()
        conn.close()
        return row

    @staticmethod
    def _task_view(row, duplicate=False):
        if row is None:
            return None
        data = {
            "task_no": row["task_no"],
            "note_id": row["note_id"],
            "note_version": row["note_version"],
            "note_title": row["note_title"],
            "status": row["status"],
            "cancel_requested": bool(row["cancel_requested"]),
            "prompt_version": row["prompt_version"],
            "simulate": row["simulate"],
            "error": None,
            "result": None,
            "created_at": row["created_at"],
            "started_at": row["started_at"],
            "finished_at": row["finished_at"],
            "updated_at": row["updated_at"],
        }
        if row["error_kind"]:
            data["error"] = {"kind": row["error_kind"], "message": row["error_message"]}
        if row["result_json"]:
            data["result"] = json.loads(row["result_json"])
        data["duplicate"] = duplicate
        return data

    def get_task(self, task_no):
        return self._task_view(self._task_row(task_no))

    def note_state(self, note_id):
        note = self._note(note_id)
        if note is None:
            return None
        conn = self.connect()
        task = conn.execute(
            "SELECT * FROM ai_tasks WHERE note_id=? ORDER BY id DESC LIMIT 1", (note_id,)
        ).fetchone()
        pack = conn.execute("SELECT * FROM review_packs WHERE note_id=?", (note_id,)).fetchone()
        conn.close()
        return {
            "note": {
                "id": note["id"],
                "title": note["title"],
                "updated_at": note["updated_at"],
                "course_name": note["course_name"],
                "input_chars": len((note["content"] or "").strip()),
                "min_input_chars": config.MIN_INPUT_CHARS,
            },
            "task": self._task_view(task),
            "pack": (
                {
                    "payload": json.loads(pack["payload"]),
                    "source": pack["source"],
                    "edited": bool(pack["edited"]),
                    "task_no": pack["task_no"],
                    "updated_at": pack["updated_at"],
                }
                if pack else None
            ),
        }

    # ---------- 创建与执行 ----------
    def create_task(self, note_id, simulate="none", version=config.PROMPT_VERSION):
        note = self._note(note_id)
        if note is None:
            raise LookupError("笔记不存在")
        text = (note["content"] or "").strip()
        # 入口安全校验：长度、脚本标记、密钥特征，与AI链路使用同一套规则
        check = security.validate_input(text)
        if not check["ok"]:
            if "长度" in check["violations"]:
                if check["chars"] < config.MIN_INPUT_CHARS:
                    raise ValueError(f"笔记正文不足{config.MIN_INPUT_CHARS}字，请先补充内容再生成")
                raise ValueError(f"笔记正文超过{config.MAX_INPUT_CHARS}字，请拆分后再生成")
            if "密钥特征" in check["violations"]:
                raise ValueError("笔记中出现疑似密钥/令牌，已拒绝处理，请删除后重试")
            if "脚本标记" in check["violations"]:
                raise ValueError("笔记包含脚本或事件属性，已按格式规则拒绝")
            raise ValueError("输入格式不符合要求，已拒绝")

        with self._lock:
            conn = self.connect()
            active = conn.execute(
                "SELECT * FROM ai_tasks WHERE note_id=? AND prompt_version=? AND status IN ('queued','running') "
                "ORDER BY id DESC LIMIT 1",
                (note_id, version),
            ).fetchone()
            if active is not None:
                conn.close()
                return self._task_view(active, duplicate=True), True
            task_no = "T" + datetime.now().strftime("%Y%m%d%H%M%S") + "-" + uuid.uuid4().hex[:4]
            now = _now()
            cur = conn.execute(
                "INSERT INTO ai_tasks(task_no,note_id,note_version,note_title,note_text,prompt_version,status,"
                "cancel_requested,simulate,created_at,updated_at) VALUES (?,?,?,?,?,?,?,0,?,?,?)",
                (task_no, note_id, note["updated_at"], note["title"], text, version, "queued", simulate, now, now),
            )
            conn.commit()
            conn.close()
        self._executor.submit(self._run, task_no)
        return self._task_view(self._task_row(task_no)), False

    def _is_cancel_requested(self, task_no):
        row = self._task_row(task_no)
        return row is None or bool(row["cancel_requested"]) or row["status"] == "cancelled"

    def _finish(self, task_no, status, result=None, error=None, started_at=None, only_if_active=True):
        conn = self.connect()
        where = " AND status IN ('queued','running')" if only_if_active else ""
        cur = conn.execute(
            "UPDATE ai_tasks SET status=?, result_json=?, error_kind=?, error_message=?, finished_at=?, "
            "updated_at=?, started_at=COALESCE(?, started_at) WHERE task_no=?" + where,
            (
                status,
                json.dumps(result, ensure_ascii=False) if result is not None else None,
                (error or {}).get("kind"),
                (error or {}).get("message"),
                _now(),
                _now(),
                started_at,
                task_no,
            ),
        )
        conn.commit()
        conn.close()
        return cur.rowcount

    def _run(self, task_no):
        row = self._task_row(task_no)
        if row is None:
            return
        if row["status"] != "queued" or row["cancel_requested"]:
            self._finish(task_no, "cancelled", only_if_active=False)
            return
        started_at = _now()
        conn = self.connect()
        conn.execute(
            "UPDATE ai_tasks SET status='running', started_at=?, updated_at=? WHERE task_no=? AND status='queued'",
            (started_at, _now(), task_no),
        )
        conn.commit()
        conn.close()

        run = self.service.generate(
            row["note_text"],
            note_title=row["note_title"],
            failure_mode=row["simulate"],
            cancel_check=lambda: self._is_cancel_requested(task_no),
        )

        # 迟到结果处理：取消后即使模型已返回也丢弃，不写入复习包
        if self._is_cancel_requested(task_no) or run.get("status") == "cancelled":
            self._finish(task_no, "cancelled", error={"kind": "cancelled", "message": "已取消，迟到结果已丢弃"})
            return

        status = run.get("status")
        if status == "ok":
            result = {
                "source": "ai",
                "run_id": run["run_id"],
                "pack": run["pack"],
                "evidence": run["evidence"],
                "usage": run["usage"],
                "latency_ms": run.get("latency_ms", 0),
                "model_returned": run.get("model_returned", ""),
                "prompt_version": run.get("prompt_version", "v2"),
                "security": run.get("security"),
            }
            if not self._save_pack_verified(row["note_id"], task_no, run["pack"], source="ai"):
                self._finish(task_no, "failed", error={
                    "kind": "write_unverified",
                    "message": "复习包写入未通过回读核对，已停止，请重新生成或重试",
                })
                return
            if self._finish(task_no, "succeeded", result=result) == 0:
                return  # 期间被取消，任务状态保持取消
            return

        error = run.get("error") or {"kind": status or "error", "message": "生成失败"}
        self._finish(task_no, "failed", error=error)

    def _save_pack(self, note_id, task_no, payload, source="ai", edited=False):
        conn = self.connect()
        conn.execute(
            "INSERT INTO review_packs(note_id,task_no,payload,source,edited,updated_at) VALUES (?,?,?,?,?,?) "
            "ON CONFLICT(note_id) DO UPDATE SET task_no=excluded.task_no, payload=excluded.payload, "
            "source=excluded.source, edited=excluded.edited, updated_at=excluded.updated_at",
            (note_id, task_no, json.dumps(payload, ensure_ascii=False), source, int(edited), _now()),
        )
        conn.commit()
        conn.close()

    def _save_pack_verified(self, note_id, task_no, payload, source="ai", edited=False):
        """写入后立即回读核对：失败先核实是否已写入，再决定重试，避免重复或半写入。"""
        for attempt in (1, 2):
            try:
                self._save_pack(note_id, task_no, payload, source=source, edited=edited)
            except sqlite3.OperationalError as error:
                security.audit("write_error", note_id=note_id, attempt=attempt,
                               error=str(error)[:60])
                time.sleep(0.2)
                continue
            conn = self.connect()
            row = conn.execute("SELECT payload FROM review_packs WHERE note_id=?", (note_id,)).fetchone()
            conn.close()
            if row is not None:
                try:
                    stored = json.loads(row["payload"])
                except json.JSONDecodeError:
                    stored = None
                if stored == payload:
                    return True
            security.audit("write_verify_failed", note_id=note_id, attempt=attempt)
        return False

    # ---------- 取消 / 降级 / 保存 ----------
    def cancel_task(self, task_no):
        row = self._task_row(task_no)
        if row is None:
            raise LookupError("任务不存在")
        if row["status"] in TERMINAL_STATUS:
            return self._task_view(row)
        conn = self.connect()
        if row["status"] == "queued":
            conn.execute(
                "UPDATE ai_tasks SET status='cancelled', cancel_requested=1, finished_at=?, updated_at=?, "
                "error_kind='cancelled', error_message='已在排队阶段取消，未调用模型' WHERE task_no=?",
                (_now(), _now(), task_no),
            )
        else:
            conn.execute(
                "UPDATE ai_tasks SET cancel_requested=1, updated_at=?, "
                "error_message='已请求取消，等待当前模型调用结束' WHERE task_no=?",
                (_now(), task_no),
            )
        conn.commit()
        conn.close()
        return self._task_view(self._task_row(task_no))

    def fallback_task(self, task_no):
        row = self._task_row(task_no)
        if row is None:
            raise LookupError("任务不存在")
        if row["status"] in ("queued", "running"):
            raise ValueError("任务仍在处理中，不能降级")
        if row["status"] == "succeeded":
            raise ValueError("任务已成功，无需降级")
        pack = rule_pack(row["note_text"], title=row["note_title"])
        result = {
            "source": "fallback",
            "run_id": None,
            "pack": pack,
            "evidence": split_evidence(clean_note(row["note_text"])),
            "usage": {},
            "latency_ms": 0,
            "model_returned": "",
            "prompt_version": "rule",
        }
        self._finish(task_no, "succeeded", result=result, only_if_active=False)
        self._save_pack_verified(row["note_id"], task_no, pack, source="fallback")
        return self._task_view(self._task_row(task_no))

    def save_pack(self, note_id, payload, source="ai_edited"):
        note = self._note(note_id)
        if note is None:
            raise LookupError("笔记不存在")
        if not isinstance(payload, dict) or not isinstance(payload.get("summary"), list):
            raise ValueError("复习包结构不合法")
        payload = validate_pack_payload(payload)
        conn = self.connect()
        task = conn.execute(
            "SELECT task_no FROM ai_tasks WHERE note_id=? AND status='succeeded' ORDER BY id DESC LIMIT 1",
            (note_id,),
        ).fetchone()
        conn.close()
        if not self._save_pack_verified(note_id, task["task_no"] if task else None, payload,
                                        source=source, edited=True):
            raise ValueError("复习包保存未通过回读核对，请重试")
        return self.note_state(note_id)

    def delete_pack(self, note_id):
        conn = self.connect()
        cur = conn.execute("DELETE FROM review_packs WHERE note_id=?", (note_id,))
        conn.commit()
        conn.close()
        if cur.rowcount == 0:
            raise LookupError("当前笔记没有已保存的复习包")

    def cleanup(self, days=config.TASK_RETENTION_DAYS):
        """清理超过保留期的终态任务记录；复习包与笔记一并保留。"""
        cutoff = (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")
        conn = self.connect()
        deleted = conn.execute(
            "DELETE FROM ai_tasks WHERE status IN ('succeeded','failed','cancelled') AND updated_at<?",
            (cutoff,),
        ).rowcount
        conn.commit()
        conn.close()
        return deleted
