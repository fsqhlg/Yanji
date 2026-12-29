"""Exercise dispatch through the scheduler with independent SQLite connections."""

from dataclasses import replace
from unittest.mock import Mock, patch

import httpx

from scripts.audit import inspect
from yanji.contracts import Study
from yanji.model import Model
from yanji.report import bundle
from yanji.runner import Runner
from yanji.store import Store

from .base import Case
from .test_lease import response


def busy(delay):
    return httpx.Response(429, headers={"Retry-After": str(delay)})


class ModelAdmission(Case):
    def setUp(self):
        super().setUp()
        self.send = Mock()
        self.model = Model(
            "limit",
            "http://127.0.0.1:8032/v1/chat/completions",
            True,
            httpx.MockTransport(self.send),
        )
        self.runner = Runner(self.store, self.model)

    def start(self, model=None):
        self.job = self.store.create(
            Study(topic="恢复流程", model=True), (model or self.model).identity, run=True
        )
        return self.job

    def test_same_model_waits_across_restart_without_a_charge(self):
        self.send.side_effect = [busy(40), response()]
        first = self.start()
        self.runner.cycle()
        self.command("pause")
        self.store = Store(self.path, self.clock)
        self.runner = Runner(self.store, self.model)
        self.start()
        self.runner.cycle()
        state = self.store.get(self.job)
        self.assertEqual(self.send.call_count, 1)
        self.assertEqual(state["usage"]["calls"], 0)
        self.assertEqual(state["events"][-1]["kind"], "throttle")
        self.assertNotIn("context", state["events"][-1])
        self.assertEqual(state["due"], self.store.get(first)["due"])
        self.clock.now += 39
        self.assertFalse(self.runner.cycle())
        self.clock.now += 1
        self.runner.cycle()
        event = self.store.get(self.job)["events"][-1]
        self.assertEqual((event["kind"], event["attempt"]), ("decision", 1))
        self.assertEqual(self.send.call_count, 2)

    def test_long_wait_survives_manual_retry_but_does_not_block_local_or_other_model(self):
        self.send.side_effect = [busy(900), response()]
        job = self.start()
        self.runner.cycle()
        self.assertEqual(self.store.get(job)["status"], "failed")
        self.command("step")
        self.runner.cycle()
        waiting = self.store.get(job)
        self.assertEqual((waiting["status"], waiting["due"]), ("once", self.clock() + 900))
        self.assertEqual(self.send.call_count, 1)
        self.create()
        self.assertEqual(self.drain()["status"], "done")
        other = replace(self.model, name="other")
        self.start(other)
        Runner(self.store, other).cycle()
        self.assertEqual(self.store.get(self.job)["phase"], "act")
        self.assertEqual(self.send.call_count, 2)

    def test_limit_arriving_after_claim_does_not_consume_a_retry_or_lose_a_pause(self):
        self.send.side_effect = [busy(4), busy(50), response()]
        first = self.start()
        self.runner.cycle()
        self.clock.now += 4
        reserve = self.store.reserve_model

        def overlap(*args):
            worker = Store(self.path, self.clock)
            job = worker.create(Study(topic="其他任务", model=True), self.model.identity, run=True)
            Runner(worker, self.model).cycle()
            self.assertEqual(worker.get(job)["due"], self.clock() + 50)
            self.command("pause")
            return reserve(*args)

        with patch.object(self.store, "reserve_model", overlap):
            self.runner.cycle()
        state = self.store.get(first)
        self.assertEqual(self.send.call_count, 2)
        self.assertEqual((state["status"], state["due"]), ("paused", self.clock() + 50))
        with self.store.connection() as db:
            self.assertEqual(db.execute("select count(*) from reservations").fetchone()[0], 0)
            self.assertEqual(
                db.execute("select attempts from runs where id=?", (first,)).fetchone()[0], 1
            )
        self.command("run")
        self.clock.now += 50
        self.runner.cycle()
        event = self.store.get(first)["events"][-1]
        self.assertEqual((event["kind"], event["attempt"]), ("decision", 2))

    def test_zero_meter_keeps_reservation_and_inconsistent_meter_cannot_authorize_tool(self):
        for prompt, completion, total in [(0, 0, 0), (300, 12, 37500), (160, 40, 180)]:
            with self.subTest(total=total):
                payload = response().json()
                payload["usage"] = dict(
                    prompt_tokens=prompt, completion_tokens=completion, total_tokens=total
                )
                self.send.return_value = httpx.Response(200, json=payload)
                self.start()
                self.runner.cycle()
                state = self.store.get(self.job)
                self.assertGreaterEqual(state["usage"]["estimated"], max(1, total))
                self.assertEqual(state["usage"]["calls"], 1)
                if total:
                    self.assertIsNone(state["pending"])
                    self.assertEqual(state["status"], "failed")
                else:
                    self.assertEqual(state["phase"], "act")
                    self.command("cancel")
                self.assertEqual(inspect(bundle(*self.store.snapshot(self.job))), [])

    def test_total_without_breakdown_prevents_over_budget_tool(self):
        payload = response().json()
        payload["usage"] = {"total_tokens": 37000}
        self.send.return_value = httpx.Response(200, json=payload)
        self.start()
        state = self.drain()
        self.assertEqual(state["usage"]["estimated"], 37000)
        self.assertEqual(state["events"][-1]["kind"], "limit")
        self.assertIsNone(state["pending"])
        packet = bundle(*self.store.snapshot(self.job))
        self.assertEqual(inspect(packet), [])
        packet["events"][-1]["reported_total"] -= 1
        self.assertIn("usage", inspect(packet))
