"""Kill a real Uvicorn worker after dispatch. A test peer records requests without network I/O."""

import asyncio
import json
import multiprocessing as mp
import os
import socket
import tempfile
import threading
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

import httpx
import uvicorn

from scripts.audit import inspect
from yanji.store import Store

CTX = mp.get_context("spawn")
QUERY = "任务恢复"


def serve(sock, root, ready, blocked):
    # This is a disposable child. Do not inherit a production DB, model or MCP configuration.
    os.environ.clear()
    os.environ["YANJI_DB"] = str(root / "isolated.db")
    from app import build

    def search(source, query):
        if (source, query) != ("wiki", QUERY):
            raise ValueError("unexpected dispatch")
        with (root / "requests").open("a") as out:
            print("received", file=out, flush=True)
            os.fsync(out.fileno())
        if blocked is not None:
            blocked.set()
            threading.Event().wait(45)  # Parent kills this process before a receipt is written.
            raise TimeoutError("fault injection point not reached")
        return [
            {
                "title": "本地测试资料",
                "text": "任务恢复后从检查点继续。",
                "url": "https://example.org/reference",
            }
        ]

    class Server(uvicorn.Server):
        async def startup(self, sockets=None):
            await super().startup(sockets)
            ready.set()

    db = Store(os.environ["YANJI_DB"], lease_seconds=2)
    # The only peer is the deterministic in-process function above. No XML/JSON parser is used.
    with patch("yanji.network.sandbox_ready", return_value=True):
        service = build(db, search=search)
        server = Server(uvicorn.Config(service, log_level="error"))
        if os.name == "nt":
            # A shared listener cannot attach to a second Windows completion port.
            asyncio.run(server.serve(sockets=[sock]), loop_factory=asyncio.SelectorEventLoop)
        else:
            server.run(sockets=[sock])


@contextmanager
def process(sock, root, blocked=None):
    ready = CTX.Event()
    child = CTX.Process(target=serve, args=(sock, root, ready, blocked))
    child.start()
    try:
        if not ready.wait(15) or not child.is_alive():
            raise RuntimeError("Uvicorn failed to start")
        yield
    finally:
        if child.is_alive():
            if blocked is not None:
                child.kill()
            else:
                child.terminate()
            child.join(8)
        if child.is_alive():
            child.kill()
            child.join()
            raise TimeoutError("service shutdown")
        child.close()


def exercise(page=None):
    """Optionally keep a Chromium tab open across the restart to verify automatic recovery."""
    with tempfile.TemporaryDirectory() as directory, socket.socket() as sock:
        root = Path(directory)
        sock.bind(("127.0.0.1", 0))
        origin = f"http://127.0.0.1:{sock.getsockname()[1]}"
        blocked = CTX.Event()

        def submit(client):
            return (
                client.post(
                    "/jobs?run=true",
                    json={"topic": QUERY, "source": "wiki"},
                    headers={"Idempotency-Key": "retry"},
                )
                .raise_for_status()
                .json()["id"]
            )

        with (
            process(sock, root, blocked),
            httpx.Client(base_url=origin, trust_env=False, timeout=12) as c,
        ):
            job = submit(c)
            url = f"/jobs/{job}"
            other = (
                c.post("/jobs?run=true", json={"topic": "保留审批", "source": "wiki"})
                .raise_for_status()
                .json()["id"]
            )
            waiting = f"/jobs/{other}"
            c.get(waiting + "/events").raise_for_status()
            untouched = c.get(waiting).raise_for_status().json()
            paused = c.post("/jobs", json={"topic": "保留暂停"}).raise_for_status().json()["id"]
            c.get(url + "/events").raise_for_status()
            before = c.get(url).raise_for_status().json()
            if before["status"] != "waiting" or untouched["status"] != "waiting":
                raise RuntimeError("approval not requested")
            if page:
                page.goto(origin + "/#task/" + str(job))
                page.get_by_text("允许检索", exact=True).click()
                page.wait_for_selector(".status.running")
            else:
                c.post(
                    url + "/control",
                    json={
                        "version": before["version"],
                        "action": "approve",
                        "challenge": before["pending"]["challenge"],
                    },
                ).raise_for_status()
            if not blocked.wait(8):
                raise TimeoutError("approved dispatch was not received")
            partial = c.get(url).raise_for_status().json()
            if not partial["events"][-1].get("granted"):
                raise RuntimeError("wrong interruption point")

        # Same socket, same DB and idempotency key. No explicit resume command.
        with process(sock, root), httpx.Client(base_url=origin, trust_env=False, timeout=14) as c:
            if submit(c) != job:
                raise RuntimeError("created duplicate job")
            stream = c.get(
                url + "/events?after=1", headers={"Last-Event-ID": str(partial["version"])}
            )
            lines = stream.raise_for_status().text.splitlines()
            ids = [int(line[4:]) for line in lines if line.startswith("id: ")]
            events = [json.loads(line[6:]) for line in lines if line.startswith("data: ")]
            packet = c.get(url + "/export/json").raise_for_status().json()
            combined = partial["events"] + events
            if (
                ids != list(range(partial["version"] + 1, packet["version"] + 1))
                or combined != packet["events"]
                or inspect(packet)
            ):
                raise RuntimeError("SSE replay diverged from the audited snapshot")
            if (
                c.get(waiting).raise_for_status().json() != untouched
                or c.get(f"/jobs/{paused}").raise_for_status().json()["status"] != "paused"
            ):
                raise RuntimeError("inactive jobs changed")
            if page:
                page.wait_for_selector(".status.done", timeout=15000)
                page.get_by_text("任务恢复后从检查点继续。", exact=False).first.wait_for()
            result = {
                "fixture_requests": len((root / "requests").read_text().splitlines()),
                "search_receipts": sum(
                    e["kind"] == "tool" and e["tool"] == "search" for e in combined
                ),
                "approved": sum(bool(e.get("granted")) for e in combined),
                "lease_reclaims": sum(e["kind"] == "expired" for e in combined),
                "last_event_id": partial["version"],
                "replayed_ids": ids,
                "audit": "pass",
                "waiting_unchanged": True,
                "paused_unchanged": True,
            }
            if [
                result[k]
                for k in ("fixture_requests", "search_receipts", "approved", "lease_reclaims")
            ] != [2, 1, 1, 1]:
                raise RuntimeError("wrong number of requests, receipts or leases")
            return result


if __name__ == "__main__":
    print(json.dumps(exercise(), indent=2))
