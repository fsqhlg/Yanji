"""Start a real HTTP service on a random loopback port with a disposable database."""

import os
import socket
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

import uvicorn

from yanji.store import Store


@contextmanager
def isolated_service(*, model=None, search=None, project_seed=None):
    with tempfile.TemporaryDirectory() as temp, socket.socket() as sock, patch.dict(os.environ):
        path = Path(temp) / "isolated.db"
        os.environ["YANJI_PROJECT_DB"] = str(Path(temp) / "projects.db")
        os.environ["YANJI_DB"] = str(path)
        for key in (
            "DEEPSEEK_API_KEY",
            "YANJI_CODE_KEY",
            "YANJI_CODE_MODEL",
            "YANJI_PASSWORD",
            "YANJI_EMBEDDINGS",
            "RESEARCH_API_KEY",
            "YANJI_LOCAL_MODEL",
            "YANJI_MCP",
            "CODEX_PREVIEW_HOST",
        ):
            os.environ.pop(key, None)
        from app import build

        app = build(None if project_seed else Store(path), model=model, search=search)
        if project_seed:
            project_seed(app.state.projects)
        sock.bind(("127.0.0.1", 0))
        origin = f"http://127.0.0.1:{sock.getsockname()[1]}"
        server = uvicorn.Server(
            uvicorn.Config(app, log_level="warning", timeout_graceful_shutdown=3)
        )
        worker = threading.Thread(target=server.run, kwargs={"sockets": [sock]})
        worker.start()
        try:
            deadline = time.monotonic() + 8
            while not server.started:
                if time.monotonic() > deadline or not worker.is_alive():
                    raise TimeoutError("server startup")
                time.sleep(0.02)
            yield origin
        finally:
            server.should_exit = True
            worker.join(8)
            if project_seed:
                app.state.projects.pool.shutdown()
            if worker.is_alive():
                raise TimeoutError("server shutdown")
