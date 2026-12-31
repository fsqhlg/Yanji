"""Single-owner HTTP API. Deploy behind an authenticated gateway or bind loopback."""

import asyncio
import json
import os
import secrets
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlsplit

from fastapi import FastAPI, Header, HTTPException, Query, Request
from fastapi import Path as PathParam
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import Field
from starlette.concurrency import run_in_threadpool
from starlette.middleware.trustedhost import TrustedHostMiddleware

from yanji import network, report, semantic
from yanji.changes import compare
from yanji.contracts import MAX_STEPS, MAX_TOKENS, Strict, Study, Unavailable, request_estimate
from yanji.examples import ARCHIVES
from yanji.model import Model
from yanji.runner import Runner, Workers
from yanji.store import Conflict, Store, public

STATIC = Path(__file__).with_name("web")
MAX_ID = 2**63 - 1
Job = Annotated[int, PathParam(gt=0, le=MAX_ID)]
Ref = Annotated[str, PathParam(pattern=r"^D[1-9][0-9]?$")]


class JobRequest(Study):
    # An assertion about the displayed backend, never a client-selected endpoint.
    expected_model: str | None = Field(default=None, min_length=1, max_length=512)


class Review(Strict):
    version: int
    index: int
    verdict: Literal["supported", "partial", "unsupported", "clear"]


class Command(Strict):
    action: Literal["run", "step", "pause", "cancel", "approve", "deny", "renew"]
    version: int
    challenge: str | None = None


def build(store=None, *, model=None, workers=True, search=None):
    db = store or Store(os.getenv("YANJI_DB", "research.db"))
    if search is None:
        if os.getenv("YANJI_MCP") == "1":
            from yanji.mcp_client import search
        else:
            search = network.search
    pool = Workers(Runner(db, model, search))
    host = os.getenv("CODEX_PREVIEW_HOST")
    hosts = ["localhost", "127.0.0.1"]
    if host:
        hosts.append(host)
    if store is not None:
        hosts.append("testserver")
    password = os.getenv("YANJI_PASSWORD")

    @asynccontextmanager
    async def lifespan(_):
        if workers:
            pool.start()
        try:
            yield
        finally:
            if workers:
                await run_in_threadpool(pool.close)

    api = FastAPI(
        title="研迹 · Research API",
        version="0.4.0",
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
    )
    api.add_middleware(TrustedHostMiddleware, allowed_hosts=hosts)

    @api.middleware("http")
    async def gate(request: Request, call_next):
        if password:
            import base64

            expected = "Basic " + base64.b64encode(("yanji:" + password).encode()).decode()
            if not secrets.compare_digest(
                request.headers.get("authorization", "").encode(), expected.encode()
            ):
                return Response(
                    status_code=401, headers={"WWW-Authenticate": 'Basic realm="Yanji"'}
                )
        if request.method not in {"GET", "HEAD"}:
            origin = request.headers.get("origin")
            if request.headers.get("sec-fetch-site") in ("cross-site", "same-site"):
                return Response(status_code=403)
            if origin:
                try:
                    origin_host = urlsplit(origin).netloc
                except ValueError:
                    return Response(status_code=403)
                if origin_host != request.headers.get("host") and not (
                    host and origin_host == host
                ):
                    return Response(status_code=403)
            if request.method == "POST":
                if (
                    request.headers.get("content-type", "").split(";")[0].strip()
                    != "application/json"
                ):
                    return JSONResponse({"detail": "请使用 JSON 请求"}, status_code=415)
                length = request.headers.get("content-length", "")
                if (
                    not length.isascii()
                    or not length.isdigit()
                    or len(length) > 6
                    or int(length) > 350000
                ):
                    return JSONResponse({"detail": "请求体过大或缺少长度"}, status_code=413)
        response = await call_next(request)
        response.headers.update(
            {
                "Cache-Control": "no-store",
                "Referrer-Policy": "no-referrer",
                "X-Content-Type-Options": "nosniff",
                "X-Frame-Options": "DENY",
                "Content-Security-Policy": "default-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'",
            }
        )
        return response

    @api.exception_handler(RequestValidationError)
    async def invalid(_, exc):
        error = exc.errors()[0]
        message = (
            error["msg"].removeprefix("Value error, ")
            if error["type"] == "value_error"
            else "请检查请求字段、格式和长度"
        )
        return JSONResponse({"detail": message}, status_code=422)

    @api.exception_handler(Conflict)
    async def conflict(_, exc):
        return JSONResponse({"detail": str(exc)}, status_code=409)

    @api.exception_handler(Unavailable)
    async def unavailable(_, exc):
        return JSONResponse({"detail": str(exc)}, status_code=503)

    @api.exception_handler(KeyError)
    async def missing(_, _exc):
        return JSONResponse({"detail": "找不到对应的任务或证据"}, status_code=404)

    @api.get("/")
    def home():
        return FileResponse(STATIC / "index.html")

    from yanji.projects.routes import mount_projects

    mount_projects(api, STATIC, enabled=store is None)

    @api.get("/examples/{key}")
    def example(key: str):
        # Never expose the reports directory or a live task through this endpoint.
        if key not in ARCHIVES:
            raise HTTPException(404, "没有此回放记录")
        path = STATIC.parent / "reports" / ARCHIVES[key]
        return FileResponse(path, media_type="application/json", filename=f"yanji-{key}.json")

    @api.get("/config")
    def config():
        return {
            "model": model.identity if model else None,
            "online": network.sandbox_ready(),
            "transport": "MCP" if search.__module__ == "yanji.mcp_client" else "HTTPS",
            "hybrid": bool(os.getenv("YANJI_EMBEDDINGS")),
            "projects": store is None,
            "max_steps": MAX_STEPS,
            "max_tokens": MAX_TOKENS,
            "reservation_base": request_estimate(0),
        }

    @api.post("/jobs", status_code=201)
    def new_job(
        data: JobRequest,
        run: bool | Literal["step"] = False,
        idempotency_key: Annotated[str | None, Header(min_length=1, max_length=100)] = None,
    ):
        if data.model and not model:
            raise Unavailable("服务端尚未配置模型")
        selected = model.identity if data.model else None
        if data.expected_model != selected:
            raise Conflict("模型设置与当前服务不一致，请刷新页面并重新选择")
        if data.source in network.ENDPOINTS and not network.sandbox_ready():
            raise Unavailable("联网解析沙箱不可用")
        if data.hybrid:
            semantic.encoder()
        study = Study.model_validate(data.model_dump(exclude={"expected_model"}))
        job = db.create(study, selected or "offline", idempotency_key, run)
        if run:
            pool.wake.set()
        return {"id": job}

    @api.get("/jobs")
    def jobs(before: Annotated[int | None, Query(gt=0, le=MAX_ID)] = None):
        return db.recent(before=before)

    @api.get("/jobs/{job}")
    def one(job: Job, response: Response):
        s, events = db.snapshot(job)
        if s["status"] == "waiting":
            # Keep a version's JSON stable across reads. Time remaining is only advisory.
            remaining = max(0, int(1000 * (s["pending"]["expires"] - db.clock())))
            response.headers["Yanji-Approval-TTL-Ms"] = str(remaining)
        return {
            **public(s),
            "events": events,
            "result_label": report.result_label(s, events),
            "synthesis_spans": report.synthesis_spans(s, events),
            "source_coverage": report.source_coverage(s),
            "verification": report.verify(s),
            "review_hint": report.review_hint(s),
        }

    @api.delete("/jobs/{job}")
    def remove_job(job: Job, version: Annotated[int, Query(gt=0, le=MAX_ID)]):
        return {"id": job, "removed_bookmarks": db.remove(job, version)}

    @api.get("/jobs/{job}/changes/{previous}")
    def changes(job: Job, previous: Job, version: Annotated[int, Query(gt=0, le=MAX_ID)]):
        if previous >= job:
            raise Conflict("请选择更早创建的研究")
        before, after = db.pair(previous, job)
        if after["version"] != version:
            raise Conflict("当前记录已变化，请刷新后再试")
        return compare(before, after)

    @api.post("/jobs/{job}/control")
    def control(job: Job, cmd: Command, response: Response):
        db.command(job, cmd.action, cmd.version, cmd.challenge)
        pool.wake.set()
        return one(job, response)

    @api.get("/jobs/{job}/events")
    async def stream(
        job: Job,
        request: Request,
        after: Annotated[int, Query(ge=0, le=MAX_ID)] = 0,
        last_event_id: Annotated[int | None, Header(ge=0, le=MAX_ID)] = None,
    ):
        await run_in_threadpool(db.get, job, internal=True)

        async def revisions():
            cursor = max(after, last_event_id or 0)
            idle = 0
            while not await request.is_disconnected():
                rows = await run_in_threadpool(db.events, job, cursor)
                for e in rows:
                    cursor = e["seq"]
                    yield f"id: {cursor}\ndata: {json.dumps(e, ensure_ascii=False)}\n\n"
                if rows:
                    idle = 0
                if not rows or rows[-1].get("status") not in ("running", "once", "pausing"):
                    try:
                        latest = await run_in_threadpool(db.get, job, internal=True)
                    except KeyError:
                        # A different tab can remove a finished task between polls.
                        break
                    if cursor >= latest["version"] and latest["status"] not in (
                        "running",
                        "once",
                        "pausing",
                    ):
                        break
                idle += 1
                if idle % 30 == 0:
                    yield ": keep-alive\n\n"
                await asyncio.sleep(0.35)

        return StreamingResponse(
            revisions(), media_type="text/event-stream", headers={"X-Accel-Buffering": "no"}
        )

    @api.get("/jobs/{job}/evidence/{ref}")
    def evidence(job: Job, ref: Ref):
        s = db.get(job, internal=True)
        verified = report.verify(s)["spans"]
        if ref not in verified:
            raise HTTPException(404, "未读资料不能作为引用")
        doc = next(d for d in s["candidates"] if d["id"] == ref)
        return {"document": doc, "valid": verified[ref]}

    @api.get("/jobs/{job}/export/{fmt}")
    def export(job: Job, fmt: Literal["json", "md"]):
        s, records = db.snapshot(job)
        if s["status"] != "done":
            raise Conflict("任务完成后才能导出")
        headers = {"Content-Disposition": f'attachment; filename="yanji-{job}.{fmt}"'}
        if fmt == "json":
            return JSONResponse(report.bundle(s, records), headers=headers)
        return Response(report.markdown(s, records), media_type="text/markdown", headers=headers)

    @api.post("/jobs/{job}/review")
    def review(job: Job, entry: Review, response: Response):
        db.review(job, entry.version, entry.index, entry.verdict)
        return one(job, response)

    @api.get("/memory")
    def memory():
        return db.memories()

    @api.post("/jobs/{job}/memory/{ref}")
    def save(job: Job, ref: Ref):
        db.remember(job, ref)
        return db.memories()

    @api.delete("/memory/{entry}")
    def remove(entry: Job):
        db.forget(entry)
        return db.memories()

    api.mount("/static", StaticFiles(directory=STATIC), name="static")
    return api


app = build(model=Model.configured())
