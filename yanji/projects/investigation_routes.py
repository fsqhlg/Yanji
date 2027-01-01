"""Durable, single-worker investigations. One approval authorizes one cloud request."""

import json
import os
import time
from contextlib import closing, contextmanager
from dataclasses import replace
from typing import Literal
from uuid import uuid4

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from . import adaptive, deepseek, engine, hybrid, investigation, investigation_bench, review_routes

ACTIVE = ("running", "pausing")


class Start(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    question: str = Field(min_length=1, max_length=500)
    ref: str = Field(default="", pattern=r"^(S[1-9][0-9]{0,4})?$")
    model: str = Field(default="local", max_length=40)
    max_calls: int = Field(default=4, ge=2, le=7, strict=True)
    strategy: Literal["classic", "adaptive"] = "classic"


class Control(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["pause", "resume", "confirm"]
    revision: int = Field(ge=1, strict=True)


def _key():
    return os.getenv("DEEPSEEK_API_KEY", "").strip()


def _local_issue(run, name):
    if run["model"] != "local":
        return ""
    if not name:
        return "未配置本机模型，请恢复原配置后刷新。"
    if run.get("local_model") and name != run["local_model"]:
        return "本机模型别名已变化。请恢复原别名后刷新，或另建调查。"
    return ""


def _prepare(run):
    """Use identical inputs and budget checks for preview, resume and dispatch."""

    def prepare_request(final):
        req = investigation.plan(dict(run, conclude=final))
        if run["model"] == "local":
            if issue := _local_issue(run, os.getenv("YANJI_CODE_MODEL")):
                raise engine.ModelError(issue)
            return req, None, len((engine.SYSTEM + req.prompt).encode("utf-8"))
        if (
            req.evidence is not None
            and run.get("report_retry")
            and run.get("route") not in ("direct", "investigate")
        ):
            req = replace(
                req,
                prompt=req.prompt
                + (
                    "\n上次输出校验未通过。重新独立生成一个 JSON 对象，"
                    "逐个核实引用编号，每项只选 1 至 2 个编号。禁止多余文字或第二个对象。"
                ),
            )
        payload = deepseek.build_payload(run["model"], req.prompt, req.schema, req.limit)
        return req, payload, deepseek.prompt_size(payload)

    # Keep one confirmation available for correcting a malformed cloud report.
    reserve = (
        run["model"] != "local"
        and run["max_calls"] >= 4
        and run["max_calls"] - run["calls"] == 2
        and any(s["anchors"] for s in run["steps"])
    )
    req, payload, size = prepare_request(run["conclude"] or reserve)
    # Leave room for a UTF-8 report prompt including its schema and example.
    if req.evidence is None and (
        run["prompt_bytes"] + size + 40_000 > investigation.MAX_PROMPT_BYTES
        or run["reserved_output"] + req.limit + 1250 > investigation.MAX_OUTPUT_TOKENS
    ):
        req, payload, size = prepare_request(True)
    _check_budget(run, req, size)
    return req, payload, size


def _resume(run):
    if run["status"] not in ("paused", "failed") or run["calls"] >= run["max_calls"]:
        return False
    try:
        _prepare(run)
        return True
    except engine.ModelError:
        return False


def _view(run):
    return dict(
        run,
        cloud_ready=bool(_key()),
        can_resume=_resume(run),
        resume_issue=_local_issue(run, os.getenv("YANJI_CODE_MODEL"))
        if run["status"] in ("paused", "failed") and run["calls"] < run["max_calls"]
        else "",
        steps=[{k: v for k, v in s.items() if k != "text"} for s in run["steps"]],
    )


def _load(db, pid, rid):
    row = db.execute("SELECT data FROM investigations WHERE pid=? AND id=?", (pid, rid)).fetchone()
    if not row:
        raise HTTPException(404, "调查记录已移除。")
    return json.loads(row[0])


def _save(db, run, status, message=""):
    run.update(status=status, message=message, revision=run["revision"] + 1)
    if status not in ("preview", "running"):
        run["preview"] = None
    db.execute(
        "UPDATE investigations SET status=?,data=? WHERE pid=? AND id=?",
        (status, json.dumps(run, ensure_ascii=False), run["pid"], run["id"]),
    )


def _next(db, run):
    if run["model"] == "local":
        _save(db, run, "running")
        return
    _, run["preview"], _ = _prepare(run)
    _save(db, run, "preview", "确认后仅发送下方这一次请求。")


def _check_budget(run, req, size):
    if (
        run["calls"] >= run["max_calls"]
        or run["prompt_bytes"] + size > investigation.MAX_PROMPT_BYTES
        or run["reserved_output"] + req.limit > investigation.MAX_OUTPUT_TOKENS
    ):
        raise engine.ModelError("已达到调查预算上限，保留已有证据。")


def _slot(db):
    n = db.execute(
        "SELECT count(*) FROM investigations WHERE status IN ('running','pausing')"
    ).fetchone()[0]
    if n >= 5:
        raise HTTPException(429, "调查队列已满，请稍后再试。")


class Investigations:
    def __init__(self, store):
        self.store = store
        self.recovered = False

    @contextmanager
    def transaction(self):
        # The app runs with one process and one inference executor. Recover lazily
        # so that merely importing app.py never creates or alters a project DB.
        with closing(self.store.db()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if not self.recovered:
                rows = db.execute(
                    "SELECT data FROM investigations WHERE status IN ('running','pausing')"
                ).fetchall()
                for row in rows:
                    _save(
                        db,
                        json.loads(row[0]),
                        "paused",
                        "服务中断，已保留上一步。未返回的请求计入调用上限。",
                    )
                db.commit()
                self.recovered = True
                db.execute("BEGIN IMMEDIATE")
            yield db

    def listing(self, pid: str):
        with self.transaction() as db:
            if not db.execute("SELECT 1 FROM projects WHERE id=?", (pid,)).fetchone():
                raise HTTPException(404, "项目已移除。")
            rows = db.execute(
                """SELECT id,status,json_extract(data,'$.question') AS question,
                json_extract(data,'$.ref') AS ref,json_extract(data,'$.model') AS model,
                json_extract(data,'$.created') AS created FROM investigations
                WHERE pid=? ORDER BY rowid DESC""",
                (pid,),
            )
            return dict(
                runs=[dict(r) for r in rows],
                local_model=os.getenv("YANJI_CODE_MODEL", ""),
                cloud_ready=bool(_key()),
                cloud_models=deepseek.MODEL_IDS,
            )

    def get(self, pid: str, rid: str):
        with self.transaction() as db:
            return _view(_load(db, pid, rid))

    def remove(self, pid: str, rid: str):
        with self.transaction() as db:
            if _load(db, pid, rid)["status"] in ACTIVE:
                raise HTTPException(409, "请先暂停当前调查。")
            db.execute("DELETE FROM investigations WHERE pid=? AND id=?", (pid, rid))
        return {"removed": rid}

    def create(self, pid: str, req: Start):
        if req.model not in ("local", *deepseek.MODEL_IDS):
            raise HTTPException(422, "请选择支持的模型。")
        alias = os.getenv("YANJI_CODE_MODEL")
        if req.model == "local" and not alias:
            raise HTTPException(422, "未配置本地模型。")
        try:
            data = self.store.get(pid)
        except KeyError:
            raise HTTPException(404, "项目已移除。") from None
        try:
            route = "classic"
            steps = []
            translate = (
                req.strategy == "adaptive"
                and not req.ref
                and hybrid.needs_translation(req.question)
            )
            if translate:
                steps = [hybrid.catalog(data, req.question)]
                route = "investigate"
            elif req.strategy == "adaptive" and not req.ref:
                steps, confident = adaptive.initial(data, req.question)
                route = "direct" if confident else "investigate"
            if not steps:
                steps = investigation.initial_steps(data, req.question, req.ref)
                route = "pinned" if req.ref else route
        except (KeyError, ValueError):
            raise HTTPException(422, "无法定位起点，请检查源码编号或问题。") from None
        rid = uuid4().hex
        run = dict(
            **req.model_dump(),
            id=rid,
            pid=pid,
            sha=data["sha"],
            created=int(time.time()),
            revision=0,
            calls=0,
            tokens=0,
            prompt_bytes=0,
            reserved_output=0,
            route=route,
            initial_count=len(steps),
            conclude=route == "direct",
            steps=steps,
            report=None,
            preview=None,
        )
        if translate:
            run["phase"] = "rewrite"
        if route in ("direct", "investigate"):
            run["assess"] = True
        with self.transaction() as db:
            if not db.execute("SELECT 1 FROM projects WHERE id=?", (pid,)).fetchone():
                raise HTTPException(404, "项目已移除。")
            if req.model == "local":
                run["local_model"] = alias
                _slot(db)
            db.execute("INSERT INTO investigations VALUES(?,?,?,?)", (rid, pid, "", "{}"))
            _next(db, run)
        return self._enqueue(run)

    def control(self, pid: str, rid: str, req: Control):
        with self.transaction() as db:
            run = _load(db, pid, rid)
            if req.revision != run["revision"]:
                raise HTTPException(409, "调查进度已更新，请刷新记录。")
            if req.action == "pause" and run["status"] == "running":
                _save(db, run, "pausing", "正在暂停，已发出的请求会先完成。")
            elif req.action == "resume" and run["status"] in ("paused", "failed"):
                if issue := _local_issue(run, os.getenv("YANJI_CODE_MODEL")):
                    raise HTTPException(409, issue)
                if not _resume(run):
                    raise HTTPException(409, "当前进度不支持此操作。")
                if run["model"] == "local":
                    _slot(db)
                try:
                    _next(db, run)
                except engine.ModelError as exc:
                    raise HTTPException(409, str(exc)) from exc
            elif req.action == "confirm" and run["status"] == "preview" and run["preview"]:
                if not _key():
                    raise HTTPException(409, "请先在服务端配置 DeepSeek 密钥。")
                _slot(db)
                _save(db, run, "running")
            else:
                raise HTTPException(409, "当前进度不支持此操作。")
        return self._enqueue(run)

    def _enqueue(self, run):
        if run["status"] == "running":
            try:
                self.store.pool.submit(self.work, run["pid"], run["id"])
            except RuntimeError:
                with self.transaction() as db:
                    run = _load(db, run["pid"], run["id"])
                    _save(db, run, "failed", "工作队列暂不可用，本次没有发出请求。")
        return _view(run)

    def _reserve(self, db, run):
        req, payload, size = _prepare(run)
        if run["model"] == "local":
            reader = engine.Reader(single_attempt=True)
            # Check the exact alias captured by this reader, including the gap
            # between queuing and dispatch. Never charge a changed binding.
            if issue := _local_issue(run, reader.name):
                raise engine.ModelError(issue)
            if not run.get("local_model"):
                # Older records did not store the alias. Never relabel prior calls.
                run["local_model"] = reader.name
                run["local_model_from"] = run["calls"] + 1
        else:
            if not run["preview"] or payload != run["preview"]:
                raise engine.ModelError("发送内容已变化，需重新预览。")
            reader = deepseek.DeepSeekReader(run["model"], key=_key(), max_calls=1)
        run["calls"] += 1
        run["prompt_bytes"] += size
        run["reserved_output"] += req.limit
        run["preview"] = None
        if req.evidence is not None:
            run["conclude"] = True
        _save(db, run, "running", "正在整理证据" if run["conclude"] else "正在选择下一步")
        return req, reader

    def work(self, pid, rid):
        # Each loop iteration consumes at most one model call. Persist the reservation
        # before dispatch and the observation before progressing to the next call.
        while True:
            reader = None
            try:
                with self.transaction() as db:
                    run = _load(db, pid, rid)
                    if run["status"] == "pausing":
                        _save(db, run, "paused")
                        return
                    if run["status"] != "running":
                        return
                    req, reader = self._reserve(db, run)
                try:
                    output = reader.generate(req.prompt, req.schema, req.limit)
                    if (
                        run.get("route") in ("direct", "investigate")
                        and run["model"] != "local"
                        and req.evidence is not None
                        and adaptive.contradictory_lead(output)
                    ):
                        raise deepseek.InvalidOutput("首句肯定与后文否定可能冲突，请按条件核实。")
                except deepseek.InvalidOutput as exc:
                    if run["calls"] >= run["max_calls"]:
                        raise
                    if run.get("phase"):
                        hybrid.recover(run, self.store.get(pid))
                        action = "退回本地候选，证据不足时停止回答"
                    elif req.evidence is not None:
                        if run.get("route") in ("direct", "investigate") and run.get(
                            "report_retry"
                        ):
                            raise
                        run["report_retry"] = True
                        action = "等待确认后重新整理证据"
                    else:
                        tool = investigation.fallback_action(req, run["steps"])
                        if tool:
                            safe = dict(tool=tool, arg="", purpose="本地回退，核对已有候选源码")
                            investigation.apply_result(run, self.store.get(pid), req, safe)
                            action = "改用本地只读工具 " + tool
                        elif any(s["anchors"] for s in run["steps"]):
                            run["conclude"] = True
                            action = "转入已有证据整理"
                        else:
                            raise
                    run.setdefault("recoveries", []).append(
                        dict(call=run["calls"], reason=str(exc), action=action)
                    )
                else:
                    data = self.store.get(pid) if req.evidence is None else None
                    investigation.apply_result(run, data, req, output)
                adaptive.continue_after_read(run)
                with self.transaction() as db:
                    latest = _load(db, pid, rid)
                    run.update(revision=latest["revision"], tokens=run["tokens"] + reader.tokens)
                    if run["report"]:
                        _save(db, run, "done")
                    elif latest["status"] == "pausing":
                        _save(db, run, "paused")
                    else:
                        try:
                            _next(db, run)
                        except engine.ModelError as exc:
                            _save(db, run, "failed", str(exc))
                if run["status"] != "running":
                    return
            except HTTPException:
                # The owner removed the snapshot while the request was in flight.
                return
            except Exception as exc:
                message = (
                    str(exc) if isinstance(exc, engine.ModelError) else "本轮未完成，已保留上一步。"
                )
                with self.transaction() as db:
                    try:
                        run = _load(db, pid, rid)
                    except HTTPException:
                        return
                    if reader:
                        run["tokens"] += reader.tokens
                    _save(db, run, "failed", message)
                return


def mount(api, store):
    handler = Investigations(store)
    base = "/api/projects/{pid}/investigations"
    api.get(base)(handler.listing)
    api.post(base, status_code=201)(handler.create)
    api.get(base + "/{rid}")(handler.get)
    api.delete(base + "/{rid}")(handler.remove)
    api.post(base + "/{rid}/control")(handler.control)

    review_routes.mount(api, base, handler, _load)

    @api.get("/api/projects/{pid}/investigation-assessment")
    def assess_investigations(pid: str):
        try:
            data = store.get(pid)
            with handler.transaction() as db:
                runs = [
                    json.loads(row[0])
                    for row in db.execute(
                        "SELECT data FROM investigations WHERE pid=? ORDER BY rowid DESC", (pid,)
                    )
                ]
            return {"cases": investigation_bench.results(data, runs)}
        except ValueError as exc:
            raise HTTPException(409, "题库标注与快照不一致。") from exc
