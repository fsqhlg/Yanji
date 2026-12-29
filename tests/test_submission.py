"""Creation intent survives lost replies, concurrent retries and process restart."""

import socket
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx
from fastapi.testclient import TestClient

from scripts.restart import process
from scripts.service import isolated_service
from yanji.contracts import Study, fingerprint
from yanji.store import Store

from .test_api import build
from .test_qualifiers import provider, respond

HEADERS = {"Idempotency-Key": "submission-test"}
PAYLOAD = {"topic": "检查点如何恢复？"}


class Submission(unittest.TestCase):
    def test_concurrent_step_posts_only_charge_once(self):
        calls = []
        model = provider(lambda request: respond(request, {"field": "检查点"}, "", calls))
        with (
            isolated_service(model=model) as origin,
            httpx.Client(base_url=origin, timeout=15, trust_env=False) as client,
        ):
            payload = {**PAYLOAD, "model": True, "expected_model": model.identity}

            def post(_):
                response = client.post("/jobs?run=step", json=payload, headers=HEADERS)
                return response.raise_for_status().json()["id"]

            with ThreadPoolExecutor(8) as pool:
                ids = list(pool.map(post, range(24)))
            self.assertEqual(len(set(ids)), 1)
            path = f"/jobs/{ids[0]}"
            client.get(path + "/events").raise_for_status()
            state = client.get(path).raise_for_status().json()
            self.assertEqual((state["status"], state["step"]), ("paused", 1))
            self.assertEqual([e["kind"] for e in state["events"]], ["create", "decision", "tool"])
            self.assertEqual(
                state["usage"], {"calls": 1, "estimated": 0, "input": 61, "output": 18}
            )
            self.assertEqual(post(None), ids[0])
            self.assertEqual(client.get(path).json(), state)
            self.assertEqual(len(calls), 1)
            self.assertEqual(len(client.get("/jobs").json()), 1)

    def test_step_restart_and_retired_key(self):
        with tempfile.TemporaryDirectory() as temp, socket.socket() as sock:
            root = Path(temp)
            sock.bind(("127.0.0.1", 0))
            origin = f"http://127.0.0.1:{sock.getsockname()[1]}"
            db = Store(root / "isolated.db")
            req = {"json": PAYLOAD, "headers": HEADERS}
            with TestClient(build(db, workers=False)) as client:
                job = client.post("/jobs?run=step", **req).raise_for_status().json()["id"]
                self.assertEqual(db.get(job)["status"], "once")
                self.assertEqual(db.get(job)["version"], 1)
                for mode in ("true", "false"):
                    self.assertEqual(client.post("/jobs?run=" + mode, **req).status_code, 409)
            path = f"/jobs/{job}"
            # New Uvicorn processes, same port and SQLite file, no second startup command.
            for restart in range(2):
                with (
                    process(sock, root),
                    httpx.Client(base_url=origin, timeout=12, trust_env=False) as client,
                ):
                    client.get(path + "/events").raise_for_status()
                    before = client.get(path).raise_for_status().json()
                    self.assertEqual((before["status"], before["step"]), ("paused", 1))
                    replay = client.post("/jobs?run=step", **req).raise_for_status()
                    self.assertEqual(replay.json(), {"id": job})
                    self.assertEqual(client.get(path).json(), before)
                    if restart:
                        cmd = {"version": before["version"], "action": "cancel"}
                        client.post(path + "/control", json=cmd).raise_for_status()
                        version = client.get(path).json()["version"]
                        client.delete(path + f"?version={version}").raise_for_status()
                        self.assertEqual(client.post("/jobs?run=step", **req).status_code, 409)
                        self.assertEqual(client.get("/jobs").json(), [])

    def test_original_modes_keep_their_fingerprints(self):
        with tempfile.TemporaryDirectory() as temp:
            db = Store(Path(temp) / "check.db")
            with TestClient(build(db, workers=False)) as client:
                for mode in (False, True):
                    key = str(mode)
                    request = {"json": PAYLOAD, "headers": {"Idempotency-Key": key}}
                    url = "/jobs?run=" + str(mode).lower()
                    job = client.post(url, **request).raise_for_status().json()["id"]
                    with db.connection() as conn:
                        row = conn.execute("SELECT digest FROM runs WHERE id=?", (job,)).fetchone()
                    self.assertEqual(row[0], fingerprint([Study(**PAYLOAD).model_dump(), mode]))
                    self.assertEqual(client.post("/jobs?run=step", **request).status_code, 409)
                self.assertEqual(client.post("/jobs?run=invalid", json=PAYLOAD).status_code, 422)
