"""Provider backoff outlives individual leases. No remote peers or credentials."""

import threading
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import Mock, patch

import httpx

from scripts.audit import inspect
from scripts.deadline import RESPONSE
from yanji.contracts import APPROVAL_TTL, Study, Transient
from yanji.model import Model
from yanji.report import bundle
from yanji.runner import Runner
from yanji.store import LEASE, Store

from .base import Case
from .test_network import DOC


class Dispatch(Case):
    def test_late_http_429_after_removal_survives_reopen(self):
        received, release = threading.Event(), threading.Event()
        sent = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                sent.append(self.path)
                if len(sent) == 1:
                    received.set()
                    if not release.wait(10):
                        return
                    self.send_response(429)
                    self.send_header("Retry-After", "90")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Length", str(len(RESPONSE)))
                self.end_headers()
                self.wfile.write(RESPONSE)

        with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as peer, ThreadPoolExecutor(2) as pool:
            model = Model("dispatch", f"http://127.0.0.1:{peer.server_port}/", True)
            spec = Study(topic="检查点", model=True)
            self.job = self.store.create(spec, model.identity, run=True)
            server = pool.submit(peer.serve_forever)
            try:
                pending = pool.submit(Runner(self.store, model).cycle)
                self.assertTrue(received.wait(5))
                self.command("cancel")
                cancelled = self.store.get(self.job)
                self.assertTrue(cancelled["events"][-1]["unconfirmed"])
                self.assertEqual(cancelled["usage"]["calls"], 1)
                self.store.remove(self.job, cancelled["version"])
                release.set()
                self.assertTrue(pending.result(5))
                db = Store(self.path, self.clock)
                self.assertEqual(db.recent(), [])
                job = db.create(spec, model.identity, run=True)
                runner = Runner(db, model)
                self.assertTrue(runner.cycle())
                state = db.get(job)
                self.assertEqual(len(sent), 1)
                self.assertEqual(state["usage"]["calls"], 0)
                self.assertEqual(state["events"][-1]["kind"], "throttle")
                self.assertEqual(state["due"], self.clock() + 90)
                self.clock.now += 89
                self.assertFalse(runner.cycle())
                self.clock.now += 1
                self.assertTrue(runner.cycle())
                self.assertEqual(len(sent), 2)
                self.assertEqual(db.get(job)["events"][-1]["attempt"], 1)
                self.assertFalse(inspect(bundle(*db.snapshot(job))))
            finally:
                release.set()
                peer.shutdown()
                server.result(5)

    def test_expired_lease_cannot_shorten_another_workers_wait_or_commit(self):
        def busy(_):
            self.clock.now += LEASE + 1
            with self.store.connection(write=True) as db:
                db.execute(
                    "INSERT INTO limits VALUES(?,?)",
                    ("model:" + model.identity, self.clock() + 120),
                )
            return httpx.Response(429, headers={"Retry-After": "10"})

        send = Mock(side_effect=busy)
        model = Model("dispatch", "http://127.0.0.1:8032/", True, httpx.MockTransport(send))
        self.job = self.store.create(Study(topic="恢复", model=True), model.identity, run=True)
        runner = Runner(self.store, model)
        runner.cycle()
        self.assertEqual(self.store.get(self.job)["version"], 1)
        runner.cycle()
        state = self.store.get(self.job)
        self.assertEqual(state["due"], self.clock() + 120)
        self.assertEqual([e["kind"] for e in state["events"]], ["create", "expired", "throttle"])
        self.assertEqual(state["usage"]["calls"], 1)
        self.assertEqual(send.call_count, 1)
        self.assertFalse(inspect(bundle(*self.store.snapshot(self.job))))

    def ready_pair(self, source):
        self.search = Mock(return_value=[DOC])
        self.runner = Runner(self.store, search=self.search)
        jobs = []
        for topic in ("first search", "second search"):
            jobs.append(self.create(topic, source=source))
            self.assertEqual(self.drain()["status"], "waiting")
        for self.job in jobs:
            self.command("approve")
        first = self.store.claim()
        self.assertEqual(first[0]["id"], jobs[0])
        self.job = jobs[0]
        return first, jobs[1]

    def test_late_search_check_refunds_attempt_preserves_pause_and_rechecks_approval(self):
        first, second = self.ready_pair("wiki")
        self.search.side_effect = Transient("busy", APPROVAL_TTL)
        self.runner.cycle()
        self.command("pause")
        with patch.object(self.store, "claim", return_value=first):
            self.runner.cycle()
        deferred = self.store.get(self.job)
        self.assertEqual(deferred["status"], "paused")
        self.assertEqual(deferred["events"][-1]["kind"], "throttle")
        self.assertEqual(deferred["due"], self.clock() + APPROVAL_TTL)
        self.assertEqual(self.search.call_count, 1)
        with self.store.connection() as db:
            self.assertEqual(
                db.execute("SELECT attempts FROM runs WHERE id=?", (self.job,)).fetchone()[0], 0
            )
        self.store.command(second, "cancel", self.store.get(second)["version"])
        self.command("run")
        self.clock.now += APPROVAL_TTL
        self.assertEqual(self.drain()["status"], "waiting")
        self.assertEqual(self.search.call_count, 1)
        self.search.side_effect = None
        self.command("approve")
        self.assertEqual(self.drain()["status"], "done")
        self.assertEqual(self.search.call_count, 2)
        self.assertFalse(inspect(bundle(*self.store.snapshot(self.job))))

    def test_two_claimed_arxiv_jobs_cannot_both_take_the_first_slot(self):
        first, _ = self.ready_pair("arxiv")
        self.runner.cycle()
        with patch.object(self.store, "claim", return_value=first):
            self.runner.cycle()
        self.assertEqual(self.search.call_count, 1)
        self.assertEqual(self.store.get(self.job)["due"], self.clock() + 3.2)
        self.clock.now += 3.2
        self.drain()
        self.assertEqual(self.search.call_count, 2)
        sent = next(e for e in self.store.get(self.job)["events"] if e.get("transport"))
        self.assertEqual(sent["attempt"], 1)

    def test_cancelled_search_can_only_extend_shared_wait(self):
        def cancel(*_):
            self.command("cancel")
            raise Transient("busy", 40)

        first, second = self.ready_pair("wiki")
        self.search.side_effect = cancel
        with patch.object(self.store, "claim", return_value=first):
            self.runner.cycle()
        self.assertFalse(self.runner.cycle())
        self.assertEqual(self.search.call_count, 1)
        self.assertEqual(self.store.get(self.job)["status"], "cancelled")
        self.assertEqual(self.store.get(second)["due"], self.clock() + 40)
