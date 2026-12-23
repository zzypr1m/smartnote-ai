# -*- coding: utf-8 -*-
"""实验8：SmartNote AI 基础软件 + 复习包AI能力集成服务。"""
import os
import sqlite3
from typing import Literal

from fastapi import Body, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

import config
from tasks import TaskManager

BASE = os.path.dirname(os.path.abspath(__file__))
DB = config.DB_PATH

app = FastAPI(title="SmartNote AI - AI能力集成版", version="0.8.0")
manager = TaskManager()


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
    return FileResponse(os.path.join(BASE, "static", "index.html"))


@app.get("/detail")
def detail_page():
    return FileResponse(os.path.join(BASE, "static", "detail.html"))


@app.get("/api/health")
def health():
    return {
        "status": "ok",
        "model": manager.service.client.model,
        "prompt_version": config.PROMPT_VERSION,
        "limits": {
            "min_input_chars": config.MIN_INPUT_CHARS,
            "max_input_chars": config.MAX_INPUT_CHARS,
            "retention_days": config.TASK_RETENTION_DAYS,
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


if __name__ == "__main__":
    import uvicorn

    seed()
    uvicorn.run(app, host="127.0.0.1", port=8024)
