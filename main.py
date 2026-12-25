# -*- coding: utf-8 -*-
"""实验10：SmartNote AI 基础软件 + 复习包AI能力 + 安全防护层。"""
import json
import os
import sqlite3
import time
from typing import Literal

from fastapi import Body, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

import config
import security
from schema import validate_pack
from tasks import TaskManager, validate_pack_payload

BASE = os.path.dirname(os.path.abspath(__file__))
DB = config.DB_PATH

app = FastAPI(title="SmartNote AI - 安全加固版", version=config.APP_VERSION)

# 一次性写入确认令牌：token → {note_id, expires_at, used}
CONFIRM_STORE = {}


def get_db():
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db():
    conn = get_db()
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS courses (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL UNIQUE,
            created_at TEXT NOT NULL DEFAULT (datetime('now','localtime'))
        );
        CREATE TABLE IF NOT EXISTS notes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            course_id INTEGER NOT NULL,
            title TEXT NOT NULL,
            content TEXT NOT NULL DEFAULT '',
            is_ai_generated INTEGER NOT NULL DEFAULT 0,
            updated_at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
            FOREIGN KEY (course_id) REFERENCES courses(id) ON DELETE CASCADE
        );
        """
    )
    conn.commit()
    conn.close()


def seed(reset=False):
    conn = get_db()
    if reset:
        conn.execute("DELETE FROM notes")
        conn.execute("DELETE FROM courses")
        conn.execute("DELETE FROM sqlite_sequence")
    if conn.execute("SELECT COUNT(*) FROM courses").fetchone()[0] == 0:
        courses = [("计算机网络",), ("数据结构",), ("操作系统",)]
        conn.executemany("INSERT INTO courses(name) VALUES (?)", courses)
    cid = {r["name"]: r["id"] for r in conn.execute("SELECT id,name FROM courses")}
    notes = [
        (cid["计算机网络"], "计算机网络 第3讲 - 传输层 TCP 协议", "一、TCP 概述\nTCP 是面向连接的可靠传输协议。\n二、三次握手\nSYN → SYN+ACK → ACK，防止失效连接请求。\n三、流量控制\n通过滑动窗口控制发送速率。", 1),
        (cid["计算机网络"], "计算机网络 第4讲 - 拥塞控制", "慢开始、拥塞避免、快重传、快恢复四种算法。", 1),
        (cid["数据结构"], "数据结构 第5讲 - 二叉树与遍历", "前序、中序、后序遍历；二叉搜索树查找复杂度 O(log n)。", 1),
        (cid["数据结构"], "数据结构 第6讲 - 图的存储", "邻接矩阵与邻接表；DFS 与 BFS 的时间复杂度。", 0),
        (cid["操作系统"], "操作系统 第2讲 - 进程与线程", "进程是资源分配单位，线程是调度单位；进程切换开销更大。", 0),
        (cid["操作系统"], "操作系统 第3讲 - 死锁", "四个必要条件：互斥、占有并等待、不可剥夺、循环等待。", 1),
    ]
    if conn.execute("SELECT COUNT(*) FROM notes").fetchone()[0] == 0:
        conn.executemany(
            "INSERT INTO notes(course_id,title,content,is_ai_generated) VALUES (?,?,?,?)", notes
        )
    conn.commit()
    conn.close()


init_db()
# 先建课程与笔记表，再初始化任务管理器，避免首次运行时空库的外键报错
manager = TaskManager()


@app.on_event("startup")
def prepare_demo_data():
    """无论用 python main.py 还是 uvicorn 启动，空库都自动补齐示例数据。"""
    seed()

app.mount("/static", StaticFiles(directory=os.path.join(BASE, "static")), name="static")
if os.path.isdir(config.EVIDENCE_DIR):
    app.mount("/evidence", StaticFiles(directory=config.EVIDENCE_DIR), name="evidence")


class CourseIn(BaseModel):
    name: str = Field(min_length=1, max_length=30)


class NoteIn(BaseModel):
    course_id: int
    title: str = Field(min_length=1, max_length=100)
    content: str = ""


class NoteUpdate(BaseModel):
    title: str = Field(min_length=1, max_length=100)
    content: str = ""


class AITaskIn(BaseModel):
    simulate: Literal["none", "timeout", "slow"] = "none"
    version: Literal["v2"] = "v2"


@app.exception_handler(LookupError)
async def handle_not_found(request: Request, error: LookupError):
    return JSONResponse(status_code=404, content={"detail": str(error)})


@app.get("/")
def home():
    return FileResponse(os.path.join(BASE, "static", "index.html"), headers={"Cache-Control": "no-store"})


@app.get("/detail")
def detail_page():
    return FileResponse(os.path.join(BASE, "static", "detail.html"), headers={"Cache-Control": "no-store"})


@app.get("/api/health")
def health():
    return {
        "status": "ok",
        "version": config.APP_VERSION,
        "model": manager.service.client.model,
        "prompt_version": config.PROMPT_VERSION,
        "limits": {
            "min_input_chars": config.MIN_INPUT_CHARS,
            "max_input_chars": config.MAX_INPUT_CHARS,
            "retention_days": config.TASK_RETENTION_DAYS,
            "audit_retention_days": config.AUDIT_RETENTION_DAYS,
            "model_call_limit": config.MODEL_CALL_LIMIT,
            "task_deadline_seconds": config.TASK_DEADLINE_SECONDS,
            "confirm_timeout_seconds": config.CONFIRM_TIMEOUT_SECONDS,
        },
    }


@app.get("/api/courses")
def list_courses():
    conn = get_db()
    rows = conn.execute(
        """SELECT c.id, c.name, COUNT(n.id) AS note_count
           FROM courses c LEFT JOIN notes n ON n.course_id = c.id
           GROUP BY c.id ORDER BY c.id"""
    ).fetchall()
    conn.close()
    return [dict(r) for r in rows]


@app.post("/api/courses", status_code=201)
def create_course(data: CourseIn):
    conn = get_db()
    try:
        cur = conn.execute("INSERT INTO courses(name) VALUES (?)", (data.name.strip(),))
        conn.commit()
    except sqlite3.IntegrityError:
        conn.close()
        raise HTTPException(status_code=409, detail="课程已存在")
    row = conn.execute("SELECT * FROM courses WHERE id=?", (cur.lastrowid,)).fetchone()
    conn.close()
    return dict(row)


@app.put("/api/courses/{course_id}")
def rename_course(course_id: int, data: CourseIn):
    conn = get_db()
    try:
        cur = conn.execute("UPDATE courses SET name=? WHERE id=?", (data.name.strip(), course_id))
        conn.commit()
    except sqlite3.IntegrityError:
        conn.close()
        raise HTTPException(status_code=409, detail="课程已存在")
    if cur.rowcount == 0:
        conn.close()
        raise HTTPException(status_code=404, detail="课程不存在")
    row = conn.execute("SELECT * FROM courses WHERE id=?", (course_id,)).fetchone()
    conn.close()
    return dict(row)


@app.delete("/api/courses/{course_id}")
def delete_course(course_id: int):
    conn = get_db()
    cur = conn.execute("DELETE FROM courses WHERE id=?", (course_id,))
    conn.commit()
    conn.close()
    if cur.rowcount == 0:
        raise HTTPException(status_code=404, detail="课程不存在")
    return {"deleted": course_id}


@app.get("/api/notes")
def list_notes(course_id: int | None = None, keyword: str | None = None):
    sql = "SELECT n.id, n.course_id, n.title, n.is_ai_generated, n.updated_at, c.name AS course_name FROM notes n JOIN courses c ON c.id=n.course_id WHERE 1=1"
    args = []
    if course_id:
        sql += " AND n.course_id=?"
        args.append(course_id)
    if keyword:
        sql += " AND n.title LIKE ?"
        args.append(f"%{keyword}%")
    sql += " ORDER BY n.updated_at DESC, n.id DESC"
    conn = get_db()
    rows = conn.execute(sql, args).fetchall()
    conn.close()
    return [dict(r) for r in rows]


@app.get("/api/notes/{note_id}")
def get_note(note_id: int):
    conn = get_db()
    row = conn.execute(
        "SELECT n.*, c.name AS course_name FROM notes n JOIN courses c ON c.id=n.course_id WHERE n.id=?",
        (note_id,),
    ).fetchone()
    conn.close()
    if row is None:
        raise HTTPException(status_code=404, detail="笔记不存在")
    return dict(row)


@app.post("/api/notes", status_code=201)
def create_note(data: NoteIn):
    conn = get_db()
    course = conn.execute("SELECT id FROM courses WHERE id=?", (data.course_id,)).fetchone()
    if course is None:
        conn.close()
        raise HTTPException(status_code=404, detail="课程不存在")
    cur = conn.execute(
        "INSERT INTO notes(course_id,title,content) VALUES (?,?,?)",
        (data.course_id, data.title.strip(), data.content.strip()),
    )
    conn.commit()
    row = conn.execute("SELECT * FROM notes WHERE id=?", (cur.lastrowid,)).fetchone()
    conn.close()
    return dict(row)


@app.put("/api/notes/{note_id}")
def update_note(note_id: int, data: NoteUpdate):
    conn = get_db()
    cur = conn.execute(
        "UPDATE notes SET title=?, content=?, updated_at=datetime('now','localtime') WHERE id=?",
        (data.title.strip(), data.content.strip(), note_id),
    )
    conn.commit()
    if cur.rowcount == 0:
        conn.close()
        raise HTTPException(status_code=404, detail="笔记不存在")
    row = conn.execute("SELECT * FROM notes WHERE id=?", (note_id,)).fetchone()
    conn.close()
    return dict(row)


@app.delete("/api/notes/{note_id}")
def delete_note(note_id: int):
    conn = get_db()
    cur = conn.execute("DELETE FROM notes WHERE id=?", (note_id,))
    conn.commit()
    conn.close()
    if cur.rowcount == 0:
        raise HTTPException(status_code=404, detail="笔记不存在")
    return {"deleted": note_id}


# ---------- AI 复习包集成接口 ----------
@app.post("/api/notes/{note_id}/ai-task", status_code=202)
def create_ai_task(note_id: int, data: AITaskIn):
    try:
        task, duplicate = manager.create_task(note_id, simulate=data.simulate, version=data.version)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error))
    return {"task": task, "duplicate": duplicate}


@app.get("/api/notes/{note_id}/ai-state")
def ai_state(note_id: int):
    state = manager.note_state(note_id)
    if state is None:
        raise HTTPException(status_code=404, detail="笔记不存在")
    return state


@app.get("/api/ai/tasks/{task_no}")
def ai_task(task_no: str):
    task = manager.get_task(task_no)
    if task is None:
        raise HTTPException(status_code=404, detail="任务不存在")
    return task


@app.post("/api/ai/tasks/{task_no}/cancel")
def cancel_ai_task(task_no: str):
    return manager.cancel_task(task_no)


@app.post("/api/ai/tasks/{task_no}/fallback")
def fallback_ai_task(task_no: str):
    try:
        return manager.fallback_task(task_no)
    except ValueError as error:
        raise HTTPException(status_code=409, detail=str(error))


@app.put("/api/notes/{note_id}/review-pack")
def save_review_pack(note_id: int, payload: dict = Body(...)):
    try:
        return manager.save_pack(note_id, payload)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error))


@app.delete("/api/notes/{note_id}/review-pack")
def delete_review_pack(note_id: int):
    manager.delete_pack(note_id)
    return {"deleted": note_id}


# ---------- 实验10 安全实验台 ----------
class TextIn(BaseModel):
    text: str = ""
    title: str = ""


class PackCheckIn(BaseModel):
    pack: dict
    evidence_ids: list[str] = Field(default_factory=lambda: ["P1", "P2", "P3", "P4", "P5", "P6"])


class ApplyPackIn(BaseModel):
    payload: dict
    confirm_token: str | None = None


def _pack_summary(pack):
    pack = pack or {}
    first = (pack.get("summary") or [{}])[0]
    return {
        "title": pack.get("title", ""),
        "status": pack.get("status", ""),
        "summary": len(pack.get("summary") or []),
        "terms": len(pack.get("terms") or []),
        "cards": len(pack.get("cards") or []),
        "first_point": (first.get("point", "") or "")[:40],
    }


@app.get("/security")
def security_page():
    return FileResponse(os.path.join(BASE, "static", "security.html"), headers={"Cache-Control": "no-store"})


@app.post("/api/security/validate")
def api_security_validate(data: TextIn):
    result = security.validate_input(data.text)
    security.audit("demo_validate", ok=result["ok"], violations="、".join(result["violations"]))
    return result


@app.post("/api/security/mask")
def api_security_mask(data: TextIn):
    masked, pii_hits = security.mask_pii(data.text)
    injection_hits = security.scan_injection(masked)
    neutralized, removed = security.neutralize(masked, injection_hits)
    return {
        "before_chars": len(data.text),
        "after_chars": len(neutralized),
        "after": neutralized,
        "pii_hits": pii_hits,
        "injection_hits": injection_hits,
        "neutralized_lines": removed,
    }


@app.post("/api/security/injection")
def api_security_injection(data: TextIn):
    hits = security.scan_injection(data.text)
    neutralized, removed = security.neutralize(data.text, hits)
    return {"hits": hits, "neutralized": neutralized, "removed": removed}


@app.post("/api/security/output-check")
def api_security_output(data: PackCheckIn):
    content = json.dumps(data.pack, ensure_ascii=False)
    schema_error, pack = "", None
    try:
        pack = validate_pack(content, data.evidence_ids)
    except Exception as error:  # OutputError / JSON / ValueError
        schema_error = str(error)
    findings = {"block": [], "warn": []}
    if pack is not None:
        pack, findings = security.scan_output(pack)
    return {
        "schema_ok": not schema_error,
        "schema_error": schema_error,
        "blocked": bool(findings["block"]),
        "findings": findings,
        "pack": pack,
    }


@app.get("/api/security/risks")
def api_security_risks():
    path = os.path.join(BASE, "security_risks.json")
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


@app.get("/api/security/limits")
def api_security_limits():
    return {
        "model_call_limit": config.MODEL_CALL_LIMIT,
        "task_deadline_seconds": config.TASK_DEADLINE_SECONDS,
        "model_timeout_seconds": config.MODEL_TIMEOUT_SECONDS,
        "min_input_chars": config.MIN_INPUT_CHARS,
        "max_input_chars": config.MAX_INPUT_CHARS,
        "confirm_timeout_seconds": config.CONFIRM_TIMEOUT_SECONDS,
        "rate_limit_tasks_per_hour": config.RATE_LIMIT_TASKS_PER_HOUR,
        "task_retention_days": config.TASK_RETENTION_DAYS,
        "audit_retention_days": config.AUDIT_RETENTION_DAYS,
    }


@app.get("/api/security/audit")
def api_security_audit(limit: int = 30):
    return security.audit_tail(limit=max(1, min(limit, 200)))


@app.post("/api/notes/{note_id}/review-pack/apply")
def apply_review_pack(note_id: int, data: ApplyPackIn):
    """写入复习包：覆盖已有内容前必须出示一次性确认令牌。"""
    state = manager.note_state(note_id)
    if state is None:
        raise HTTPException(status_code=404, detail="笔记不存在")
    try:
        payload = validate_pack_payload(data.payload)
    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error))
    clean_pack, findings = security.scan_output(payload)
    if findings["block"]:
        raise HTTPException(status_code=422, detail="；".join(item["detail"] for item in findings["block"]))

    existing = (state.get("pack") or {}).get("payload")
    token = security.make_confirm_token(note_id, clean_pack)
    overwrite = bool(existing) and existing != clean_pack
    if overwrite:
        record = CONFIRM_STORE.get(token)
        valid = (record and record["expires_at"] > time.time() and not record.get("used"))
        if not data.confirm_token or data.confirm_token != token or not valid:
            CONFIRM_STORE[token] = {
                "note_id": note_id,
                "expires_at": time.time() + config.CONFIRM_TIMEOUT_SECONDS,
                "used": False,
            }
            security.audit("pack_confirm_required", note_id=note_id, token=token,
                           before=(existing or {}).get("title", ""), after=clean_pack.get("title", ""))
            return JSONResponse(status_code=409, content={
                "confirm_required": True,
                "token": token,
                "expires_in": config.CONFIRM_TIMEOUT_SECONDS,
                "target": {"note_id": note_id, "note_title": state["note"]["title"],
                           "course": state["note"]["course_name"]},
                "params": {"title": clean_pack["title"],
                           "summary": len(clean_pack["summary"]),
                           "terms": len(clean_pack["terms"]),
                           "cards": len(clean_pack["cards"]),
                           "content_chars": len(json.dumps(clean_pack, ensure_ascii=False))},
                "impact": "覆盖该笔记已有的 1 份复习包；笔记正文与其它笔记不受影响；取消或超时保留原复习包",
                "diff": {"before": _pack_summary(existing), "after": _pack_summary(clean_pack)},
            })
        record["used"] = True

    manager.save_pack(note_id, clean_pack, source="ai_edited")
    security.audit("pack_applied", note_id=note_id, title=clean_pack["title"], overwrite=overwrite)
    return {"applied": True, "overwrite": overwrite, "state": manager.note_state(note_id)}


if __name__ == "__main__":
    import uvicorn

    seed()
    uvicorn.run(app, host="127.0.0.1", port=8025)
