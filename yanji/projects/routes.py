"""Local, single-owner project workspace with serial inference and per-commit history."""

import json
import logging
import os
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from typing import Literal
from uuid import uuid4

import httpx
from fastapi import HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field

from . import branches, engine, explorer, investigation_routes
from .indexing import analyze, download, repo_name, source_url

LOG = logging.getLogger(__name__)


class Request(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    action: Literal["import", "ask", "audit", "start", "reply"]
    project: str = Field(default="", max_length=40)
    text: str = Field(default="", max_length=1500)
    focus: str = Field(default="", max_length=320)
    ref: str = Field(default="", max_length=12)
    parent: str = Field(default="", max_length=40)
    turn: int = Field(default=0, ge=0, le=3)


class SearchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    text: str = Field(min_length=1, max_length=500)


class Store:
    def __init__(self, path):
        self.path = path
        self.lock = threading.Lock()
        self.pool = ThreadPoolExecutor(1, thread_name_prefix="source-reader")
        self.tasks = {}

    def db(self):
        db = sqlite3.connect(self.path, timeout=15)
        db.row_factory = sqlite3.Row
        db.executescript("""
            CREATE TABLE IF NOT EXISTS projects(
            id TEXT PRIMARY KEY,repo TEXT,sha TEXT,created INTEGER,data TEXT);
            CREATE TABLE IF NOT EXISTS entries(
            id TEXT PRIMARY KEY,pid TEXT,kind TEXT,created INTEGER,data TEXT);
            CREATE INDEX IF NOT EXISTS byproject ON entries(pid,created);
            CREATE TABLE IF NOT EXISTS investigations(
            id TEXT PRIMARY KEY,pid TEXT NOT NULL,status TEXT NOT NULL,data TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS investigation_project ON investigations(pid);
        """)
        return db

    def listing(self):
        with closing(self.db()) as db:
            return [
                dict(r)
                for r in db.execute(
                    "SELECT id,repo,sha,created FROM projects ORDER BY created DESC"
                )
            ]

    def get(self, pid):
        with closing(self.db()) as db:
            row = db.execute("SELECT data FROM projects WHERE id=?", (pid,)).fetchone()
            if not row:
                raise KeyError("项目不存在")
            return json.loads(row[0])

    def entries(self, pid):
        with closing(self.db()) as db:
            return [
                json.loads(r[0])
                for r in db.execute(
                    "SELECT data FROM entries WHERE pid=? ORDER BY created DESC,rowid DESC", (pid,)
                )
            ]

    def store(self, data, pid="", kind="", entry=""):
        if not pid:
            data["id"] = uuid4().hex
        else:
            data["id"] = entry or uuid4().hex
            data["kind"] = kind
        data["created"] = int(time.time())
        raw = json.dumps(data, ensure_ascii=False)
        with closing(self.db()) as db, db:
            if not pid:
                db.execute(
                    "INSERT INTO projects VALUES(?,?,?,?,?)",
                    (data["id"], data["repo"], data["sha"], data["created"], raw),
                )
            else:
                db.execute("BEGIN IMMEDIATE")
                if not db.execute("SELECT 1 FROM projects WHERE id=?", (pid,)).fetchone():
                    raise ValueError("项目已移除")
                if (
                    entry
                    and not db.execute(
                        "SELECT 1 FROM entries WHERE id=? AND pid=? AND kind=?", (entry, pid, kind)
                    ).fetchone()
                ):
                    raise ValueError("本场练习已移除")
                db.execute(
                    "INSERT OR REPLACE INTO entries VALUES(?,?,?,?,?)",
                    (data["id"], pid, kind, data["created"], raw),
                )
        return data["id"]

    def state(self, key):
        with self.lock:
            if key not in self.tasks:
                raise KeyError(key)
            return dict(self.tasks[key], trace=list(self.tasks[key]["trace"]))

    def update(self, key, **values):
        with self.lock:
            self.tasks[key].update(values)

    def submit(self, req):
        key = uuid4().hex
        with self.lock:
            active = [t for t in self.tasks.values() if t["status"] == "busy"]
            if len(active) >= 5:
                raise HTTPException(429, "队列已满，请稍后再试")
            if len(self.tasks) > 120:
                for old in list(self.tasks):
                    if self.tasks[old]["status"] != "busy":
                        del self.tasks[old]
                        break
            self.tasks[key] = {
                "id": key,
                "status": "busy",
                "trace": ["等待本机模型"] if active else [],
                "action": req.action,
                "project": req.project,
            }
        self.pool.submit(self.run, key, req)
        return {"id": key}

    def run(self, key, req):
        def progress(msg):
            with self.lock:
                self.tasks[key]["trace"].append(msg)

        m = engine.Reader()
        t = time.monotonic()

        def receipt():
            return dict(
                model=m.name,
                calls=m.calls,
                tokens=m.tokens,
                seconds=round(time.monotonic() - t, 1),
                trace=self.state(key)["trace"],
            )

        try:
            if not m.name:
                raise engine.ModelError("请先配置本机代码模型并重启项目工作台。")
            if req.action == "import":
                owner, sha, raw = download(req.text, progress)
                progress("解析方法和文件结构")
                data = analyze(owner, sha, raw)
                progress(f"收录 {len(data['files'])} 个文件 · {data['functions']} 个函数")
                data["focus"] = req.focus
                data["map"] = engine.overview(data, req.focus, m, progress)
                data.update(receipt())
                pid = self.store(data)
                result = {"project": pid}
            else:
                data = self.get(req.project)
                previous = next(
                    (e for e in self.entries(req.project) if e["id"] == req.parent), None
                )
                if req.action == "ask":
                    prev = ""
                    if previous and previous["kind"] == "ask":
                        earlier = previous.get("review", previous)
                        prev = (
                            previous["question"][:160]
                            + "\n上次结论，需复查："
                            + earlier["summary"][:130]
                        )
                    out = engine.answer(data, req.text, m, progress, req.ref, prev)
                    if prev:
                        out["parent"] = previous["id"]
                elif req.action == "audit":
                    out = engine.audit(data, req.text, m, progress)
                else:
                    reply = req.action == "reply"
                    if reply and (
                        not previous
                        or previous["kind"] != "interview"
                        or len(previous["turns"]) != req.turn
                        or "answer" in previous["turns"][-1]
                    ):
                        raise ValueError("该轮已作答，请刷新页面。")
                    node = previous["node"] if reply else req.ref
                    out = engine.interview(
                        data, node, previous["turns"] if reply else [], req.text, m, progress
                    )
                out.update(receipt())
                kind = "interview" if req.action in ("start", "reply") else req.action
                eid = self.store(
                    out, req.project, kind, req.parent if req.action == "reply" else ""
                )
                result = {"entry": eid}
            self.update(key, status="done", **result)
        except KeyError:
            self.update(key, status="error", error="项目或模型返回的字段缺失，请刷新后重试。")
        except (ValueError, engine.ModelError) as exc:
            self.update(key, status="error", error=str(exc)[:180])
        except httpx.HTTPError:
            self.update(
                key, status="error", error="无法连接 GitHub，请检查网络、代理和仓库地址后重试。"
            )
        except Exception:
            LOG.exception("Project task %s failed", key)
            self.update(key, status="error", error="任务未完成，请重试或检查本地服务日志。")


def mount_projects(api, static, enabled=True):
    if not enabled:
        return
    path = Path(os.getenv("YANJI_PROJECT_DB", "yanji-projects.db"))
    store = Store(path)
    api.state.projects = store
    investigation_routes.mount(api, store)

    @api.get("/projects")
    def home():
        return FileResponse(static / "projects.html")

    @api.get("/api/projects")
    def projects():
        return {"projects": store.listing(), "model": os.getenv("YANJI_CODE_MODEL", "")}

    @api.post("/api/projects/tasks", status_code=202)
    def run(req: Request):
        if not req.text and req.action != "start":
            raise HTTPException(422, "请填写内容")
        if req.action == "import":
            try:
                repo_name(req.text)
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from exc
        elif not req.project:
            raise HTTPException(422, "请先选择仓库")
        return store.submit(req)

    @api.get("/api/projects/tasks/{key}")
    def state(key: str):
        return store.state(key)

    @api.get("/api/projects/{pid}")
    def project(pid: str):
        data = store.get(pid)
        data["entries"] = store.entries(pid)
        branches.attach_checks(data, data["entries"])
        for f in data["files"]:
            f["length"] = len(f.pop("lines"))
        return data

    @api.get("/api/projects/{pid}/trace/{ref}")
    def trace(pid: str, ref: str, depth: int = 8):
        if not 1 <= depth <= 8:
            raise HTTPException(422, "追踪深度为 1 到 8 层")
        return explorer.inspect_trace(store.get(pid), ref, depth)

    @api.post("/api/projects/{pid}/locate")
    def locate(pid: str, req: SearchRequest):
        return explorer.locate(store.get(pid), req.text)

    @api.get("/api/projects/{pid}/assessment")
    def assessment(pid: str):
        try:
            return explorer.assessment(store.get(pid))
        except ValueError as exc:
            raise HTTPException(422, "当前索引与标注位置不一致，请核对语法解析版本。") from exc

    @api.get("/api/projects/{pid}/source/{ref}")
    def source(pid: str, ref: str):
        data = store.get(pid)
        c = next((x for x in data["chunks"] if x["id"] == ref), None)
        if not c:
            raise KeyError(ref)
        f = data["files"][c["file"]]
        return dict(
            **f,
            section=c,
            url=source_url(data["repo"], data["sha"], f["path"], c["start"], c["end"]),
        )

    @api.delete("/api/projects/{pid}")
    def remove(pid: str):
        with closing(store.db()) as db, db:
            db.execute("DELETE FROM investigations WHERE pid=?", (pid,))
            db.execute("DELETE FROM entries WHERE pid=?", (pid,))
            db.execute("DELETE FROM projects WHERE id=?", (pid,))
        return {"removed": pid}

    @api.delete("/api/projects/{pid}/entries/{eid}")
    def remove_entry(pid: str, eid: str):
        with closing(store.db()) as db, db:
            db.execute("DELETE FROM entries WHERE pid=? AND id=?", (pid, eid))
        return {"removed": eid}
