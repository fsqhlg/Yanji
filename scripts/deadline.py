"""Small real HTTP/1.1 deadline and takeover drill. No provider, proxy or remote DNS."""

import json
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from scripts.audit import inspect
from yanji import network, runner
from yanji.context import build_context
from yanji.contracts import Study, Transient, initial, request_estimate
from yanji.model import Model
from yanji.report import bundle
from yanji.skills import skill
from yanji.store import Store

TIMEOUT = 0.50
HEARTBEAT = 0.75
LEASE = 0.36
SECOND_AT = 1.35
RESPONSE = json.dumps(
    {
        "choices": [
            {
                "message": {
                    "tool_calls": [
                        {
                            "type": "function",
                            "function": {"name": "plan", "arguments": '{"questions":["检查点"]}'},
                        }
                    ]
                }
            }
        ],
        "usage": {"prompt_tokens": 86, "completion_tokens": 24},
    }
).encode()


@contextmanager
def peer(disconnected=None):
    """Finite scripted responses. A second POST is always answered promptly."""
    received = threading.Event()
    requests = []
    stop = threading.Event()

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):
            pass

        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            self.do_GET()

        def do_GET(self):
            path = self.path
            requests.append(path)
            received.set()
            if path == "/lease":
                path = "/headers" if len(requests) == 1 else "/ok"
            body = b"" if path == "/empty" else RESPONSE
            try:
                self.wfile.write(b"HTTP/1.1 200 OK\r\nConnection: close\r\n")
                if path in ("/headers", "/empty"):
                    for _ in range(32):
                        if stop.wait(0.06):
                            return
                        self.wfile.write(b"X-Progress: 1\r\n")
                self.wfile.write(f"Content-Length: {len(body)}\r\n\r\n".encode())
                if path == "/disconnect":
                    self.connection.settimeout(2)
                    self.wfile.write(body[:1])
                    if not self.connection.recv(1):
                        disconnected.set()
                    return
                if path == "/chunks":
                    for b in body[:18]:
                        if stop.wait(0.06):
                            return
                        self.wfile.write(bytes([b]))
                    body = body[18:]
                if path == "/tail":
                    if stop.wait(0.34):
                        return
                    self.wfile.write(body[:-1])
                    if stop.wait(0.95):
                        return
                    body = body[-1:]
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass
            finally:
                self.close_connection = True

    class Server(ThreadingHTTPServer):
        daemon_threads = False

    with Server(("127.0.0.1", 0), Handler) as service:
        worker = threading.Thread(target=service.serve_forever, args=(0.01,))
        worker.start()
        try:
            yield f"http://127.0.0.1:{service.server_port}", requests, received
        finally:
            stop.set()
            service.shutdown()
            worker.join(3)
            assert not worker.is_alive()


def timing():
    measurements = {}
    with peer() as (origin, requests, _):
        for path in ("ok", "headers", "empty", "chunks", "tail"):
            start = time.monotonic()
            try:
                data = network.request_bytes(origin + "/" + path, timeout=TIMEOUT, trust_env=False)
                outcome = "complete" if data == RESPONSE else "empty"
            except Transient:
                outcome = "transient"
            measurements[path] = {
                "outcome": outcome,
                "ms": round(1000 * (time.monotonic() - start)),
            }
        assert requests == ["/" + name for name in measurements]
    return measurements


def takeover(*, cancel=False, retry=None):
    # Scale only the heartbeat thread's view of 180s. Lease and real HTTP clocks stay real.
    def monotonic():
        now = time.monotonic()
        return now * (180 / HEARTBEAT) if threading.current_thread().name == "yanji-lease" else now

    def shortened(url, **opts):
        assert opts["timeout"] == 120 and not opts["trust_env"]
        return network.request_bytes(url, **{**opts, "timeout": TIMEOUT})

    with (
        tempfile.TemporaryDirectory() as root,
        peer() as (origin, requests, received),
        patch.object(runner, "time", SimpleNamespace(monotonic=monotonic)),
        # The probe must precede an eligible retry even on a slow client startup.
        patch.object(runner, "random", SimpleNamespace(random=lambda: 0.75)),
        patch("yanji.model.request_bytes", side_effect=shortened),
        ThreadPoolExecutor(max_workers=1) as pool,
    ):
        db = Store(Path(root) / "job.db", lease_seconds=LEASE)
        model = Model("fixture", origin + ("/headers" if retry == "fail" else "/lease"), True)
        spec = Study(topic="检查点恢复", model=True)
        if retry == "limit":
            # Leave one token after the first missing receipt, including on reopen.
            state = initial(spec, model.identity, skill(spec.skill), [], [])
            ceiling = request_estimate(build_context(state)[1]["bytes"]) + 1
            spec = Study(**spec.model_dump(), token_budget=ceiling)
        job = db.create(spec, model.identity, run=True)
        first = pool.submit(runner.Runner(db, model).cycle)
        assert received.wait(3)
        with db.connection() as conn:
            estimate = conn.execute("SELECT estimate FROM reservations").fetchone()[0]
        if cancel:
            db.command(job, "cancel", db.get(job)["version"])
        elif retry:
            assert first.result(5)
        else:
            time.sleep(SECOND_AT)
        busy = not first.done()
        if not busy and not cancel:
            assert db.get(job)["due"] > time.time(), "missed pre-retry observation"
        other = runner.Runner(Store(db.path, lease_seconds=LEASE), model).cycle()
        assert first.result(5)
        if retry:
            assert not other and db.get(job)["events"][-1]["kind"] == "retry"
            if retry == "limit":
                assert db.get(job)["token_budget"] == estimate + 1
            for _ in range(2 if retry == "fail" else 1):
                # Advance the store clock past backoff on reopen. The HTTP
                # deadline uses the real monotonic clock throughout.
                due = db.get(job)["due"]
                assert due > time.time()
                offset = due + 1 - time.time()
                resumed = Store(
                    db.path,
                    clock=lambda offset=offset: time.time() + offset,
                    lease_seconds=LEASE,
                )
                assert runner.Runner(resumed, model).cycle()
        packet = bundle(*db.snapshot(job))
        assert not inspect(packet), inspect(packet)
        with db.connection() as conn:
            assert conn.execute("SELECT count(*) FROM reservations").fetchone()[0] == 0
        return {
            "initial_estimate": estimate,
            "received": len(requests),
            "first_in_flight": busy,
            "second_claim": other,
            "events": [e["kind"] for e in packet["events"]],
            "status": packet["status"],
            "usage": packet["usage"],
        }


def cleanup():
    before = set(threading.enumerate())
    disconnected = threading.Event()
    with peer(disconnected) as (origin, requests, _):
        try:
            network.request_bytes(origin + "/disconnect", timeout=TIMEOUT, trust_env=False)
        except Transient:
            assert disconnected.wait(0.5)
        else:
            raise AssertionError("missing deadline")
    return {
        "closed": disconnected.is_set(),
        "received": len(requests),
        "extra_threads": len(set(threading.enumerate()) - before),
    }


if __name__ == "__main__":
    print(
        json.dumps(
            {
                "http": timing(),
                "lease": takeover(),
                "cancel": takeover(cancel=True),
                "resumed": takeover(retry="ok"),
                "limited": takeover(retry="limit"),
                "exhausted": takeover(retry="fail"),
                "cleanup": cleanup(),
            },
            indent=2,
        )
    )
