"""Lease safety and uncertain model charges. All providers are local fixtures."""

import json
import threading
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import httpx

from yanji.contracts import MAX_TOKENS, Study
from yanji.model import Model
from yanji.runner import Runner
from yanji.store import LEASE, Store, event

from .base import Case


def response():
    choice = {
        "type": "function",
        "function": {"name": "plan", "arguments": json.dumps({"questions": ["恢复"]})},
    }
    return httpx.Response(
        200,
        json={
            "choices": [{"message": {"tool_calls": [choice]}}],
            "usage": {"prompt_tokens": 86, "completion_tokens": 24},
        },
    )


class LeaseSafety(Case):
    def job_with_model(self, handler):
        model = Model(
            "fixture",
            "http://127.0.0.1:8032/v1/chat/completions",
            True,
            httpx.MockTransport(handler),
        )
        self.job = self.store.create(Study(topic="持久运行", model=True), model.identity, run=True)
        self.runner = Runner(self.store, model)

    def reservations(self):
        with self.store.connection() as db:
            return [r["estimate"] for r in db.execute("SELECT estimate FROM reservations")]

    def test_reserve_before_dispatch_and_clear_on_receipt(self):
        charges = []

        def send(_):
            charges.extend(self.reservations())
            return response()

        self.job_with_model(send)
        self.runner.cycle()
        self.assertEqual(len(charges), 1)
        self.assertGreater(charges[0], 86 + 24)
        self.assertEqual(self.reservations(), [])
        self.assertEqual(
            self.store.get(self.job)["usage"],
            {"calls": 1, "input": 86, "output": 24, "estimated": 0},
        )

    def test_dropped_receipt_is_debited_once_then_budget_checked(self):
        self.job_with_model(lambda _: self.fail("budget overrun"))
        _, token, _ = self.store.claim()
        self.assertTrue(self.store.reserve_model(self.job, token, MAX_TOKENS - 1))
        self.clock.now += LEASE + 1
        self.assertFalse(self.store.renew(self.job, token))
        s = self.drain()
        self.assertEqual(s["usage"]["estimated"], MAX_TOKENS - 1)
        self.assertEqual(s["usage"]["calls"], 1)
        self.assertEqual(s["status"], "done")
        self.assertEqual([e["kind"] for e in s["events"]], ["create", "expired", "limit"])
        self.assertEqual(self.reservations(), [])

    def test_new_lease_rejects_old_heartbeat_and_reservation(self):
        job = self.create()
        original, old, _ = self.store.claim()
        self.clock.now += LEASE + 1
        current, new, _ = self.store.claim()
        self.assertFalse(self.store.renew(job, old))
        self.assertFalse(self.store.reserve_model(job, old, 100))
        self.assertFalse(self.store.commit(original, old, event("late", "ignored")))
        self.assertTrue(self.store.renew(job, new))
        self.assertTrue(self.store.commit(current, new, event("ok", "accepted")))

    def test_inflight_cancellation_accounts_for_unknown_cost(self):
        def send(_):
            self.command("cancel")
            return response()

        self.job_with_model(send)
        self.runner.cycle()
        s = self.store.get(self.job)
        self.assertEqual(s["status"], "cancelled")
        self.assertEqual(s["usage"]["calls"], 1)
        self.assertGreater(s["usage"]["estimated"], 0)
        self.assertTrue(s["events"][-1]["unconfirmed"])
        self.assertEqual(self.reservations(), [])

    def test_slow_provider_survives_expiry_of_original_lease(self):
        # Drive the DB clock manually; synchronize the real heartbeats using events.
        self.store = Store(self.path, self.clock, lease_seconds=0.3)
        started = threading.Event()
        renewed = threading.Event()
        release = threading.Event()

        def send(_):
            started.set()
            if not release.wait(5):
                raise TimeoutError
            return response()

        self.job_with_model(send)
        heartbeat = self.store.renew

        def renew(*args):
            ok = heartbeat(*args)
            if ok and self.clock.now > 1_800_000_000.1:
                renewed.set()
            return ok

        with patch.object(self.store, "renew", renew), ThreadPoolExecutor(1) as pool:
            future = pool.submit(self.runner.cycle)
            try:
                self.assertTrue(started.wait(4))
                self.clock.now += 0.2
                self.assertTrue(renewed.wait(4))
                self.clock.now += 0.15
                self.assertIsNone(self.store.claim())
            finally:
                release.set()
            self.assertTrue(future.result())
        s = self.store.get(self.job)
        self.assertEqual(s["phase"], "act")
        self.assertEqual(s["usage"]["estimated"], 0)

    def test_lost_worker_during_pause_is_auditable(self):
        from scripts.audit import inspect
        from yanji.report import bundle

        self.create()
        self.store.claim()
        self.command("pause")
        self.clock.now += LEASE + 1
        self.assertEqual(self.drain()["status"], "paused")
        self.command("run")
        self.drain()
        packet = bundle(self.store.get(self.job, internal=True), self.store.events(self.job, 0))
        self.assertEqual(inspect(packet), [])
