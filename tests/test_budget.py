"""A task may lower the model ceiling, never reset it on retry or resume."""

from copy import deepcopy
from unittest.mock import Mock

import httpx
from fastapi.testclient import TestClient

from scripts.audit import inspect
from yanji.context import build_context
from yanji.contracts import MAX_TOKENS, Study, fingerprint, request_estimate
from yanji.model import Model
from yanji.report import bundle, markdown
from yanji.runner import Runner
from yanji.store import LEASE, Store

from .base import Case
from .test_api import build
from .test_lease import response


def rehash(packet):
    packet.pop("checksum")
    packet["checksum"] = fingerprint(packet)
    return inspect(packet)


class TaskBudget(Case):
    def setUp(self):
        super().setUp()
        self.send = Mock(side_effect=lambda _: response())
        self.model = Model("meter", "http://127.0.0.1:8032/", True, httpx.MockTransport(self.send))
        self.runner = Runner(self.store, self.model)
        self.spec = {"topic": "恢复任务", "model": True}

    def start(self, ceiling):
        self.job = self.store.create(
            Study(**self.spec, token_budget=ceiling), self.model.identity, run=True
        )
        return self.store.get(self.job, internal=True)

    def packet(self):
        return bundle(*self.store.snapshot(self.job))

    def test_strict_ceiling_and_legacy_creation_key(self):
        client = self.enterContext(TestClient(build(self.store, model=self.model, workers=False)))
        data = {**self.spec, "expected_model": self.model.identity}

        def post(key, **opts):
            return client.post(
                "/jobs?run=step", json={**data, **opts}, headers={"Idempotency-Key": key}
            )

        for value in (False, "1000", 1.5, 0, -1, None, MAX_TOKENS + 1):
            self.assertEqual(post("bad", token_budget=value).status_code, 422)
        self.assertEqual(
            client.post("/jobs", json={"topic": "测试", "token_budget": 100}).status_code, 422
        )
        original = post("old").raise_for_status().json()
        self.assertEqual(original, post("old", token_budget=MAX_TOKENS).json())
        with self.store.connection() as db:
            saved = db.execute("SELECT digest FROM runs WHERE id=?", (original["id"],)).fetchone()
        legacy = Study(**self.spec).model_dump(exclude={"token_budget"})
        self.assertEqual(saved[0], fingerprint([legacy, "step"]))
        result = post("lower", token_budget=3000).raise_for_status().json()
        self.assertEqual(post("lower", token_budget=3000).json(), result)
        self.assertEqual(post("lower", token_budget=4000).status_code, 409)
        self.assertEqual(post("lower").status_code, 409)
        self.assertEqual(len(self.store.recent()), 2)

    def test_estimate_boundary_restart_and_offline_audit(self):
        state = self.start(MAX_TOKENS)
        required = request_estimate(build_context(state)[1]["bytes"])
        self.command("cancel")
        self.start(required - 1)
        self.assertEqual(self.drain()["usage"]["calls"], 0)
        self.send.assert_not_called()
        packet = self.packet()
        self.assertEqual(inspect(packet), [])
        self.assertEqual(packet["events"][-1]["required_tokens"], required)
        packet["events"][-1]["required_tokens"] += 1
        self.assertIn("budget", rehash(packet))

        self.start(required)
        self.runner.cycle()
        self.assertEqual(self.store.get(self.job)["phase"], "act")
        self.store = Store(self.path, self.clock)
        self.runner = Runner(self.store, self.model)
        self.assertEqual(self.drain()["usage"]["calls"], 1)
        self.assertEqual(self.send.call_count, 1)
        packet = self.packet()
        self.assertEqual(inspect(packet), [])
        self.assertEqual(packet["token_budget"], required)
        self.assertIn(str(required), markdown(packet))
        for value in (False, required - 1, MAX_TOKENS + 1, "1000"):
            changed = deepcopy(packet)
            changed["token_budget"] = changed["events"][0]["token_budget"] = value
            self.assertIn("budget", rehash(changed))
        del packet["token_budget"]
        self.assertIn("budget", rehash(packet))

    def test_lost_receipt_counts_against_the_same_ceiling(self):
        self.start(2400)
        state, token, _ = self.store.claim()
        estimate = request_estimate(build_context(state)[1]["bytes"])
        self.assertTrue(estimate <= 2400 < 2 * estimate)
        self.store.reserve_model(self.job, token, estimate)
        self.clock.now += LEASE + 1
        final = self.drain()
        self.assertEqual(final["usage"]["estimated"], estimate)
        self.send.assert_not_called()
        self.assertEqual(inspect(self.packet()), [])
        self.assertEqual(final["events"][-1]["required_tokens"], estimate)
        # A lost receipt can only consume what was reserved before dispatch.
        for delta, issue in (({"estimated": 2401}, "budget"), ({"input": 10}, "usage")):
            packet = self.packet()
            lost = next(e for e in packet["events"] if e.get("unconfirmed"))
            lost["usage"].update(delta)
            packet["usage"].update(delta)
            self.assertIn(issue, rehash(packet))

    def test_partial_lower_bound_and_conflict_are_not_refunds(self):
        for parts, expected, kind in (
            ({"prompt_tokens": 37000}, 37000, "limit"),
            ({"completion_tokens": 37000, "total_tokens": 5000}, 37000, "failure"),
            ({"prompt_tokens": 4100, "total_tokens": 3000}, 4100, "failure"),
            (
                {"prompt_tokens": 4100, "completion_tokens": False, "total_tokens": 5100},
                5100,
                "limit",
            ),
        ):
            with self.subTest(parts=parts):
                self.start(4000)
                data = response().json()
                data["usage"] = parts
                self.send.side_effect = [httpx.Response(200, json=data)]
                self.send.reset_mock()
                state = self.drain()
                self.assertEqual(self.send.call_count, 1)
                self.assertEqual(
                    state["usage"], dict(calls=1, estimated=expected, input=0, output=0)
                )
                self.assertIsNone(state["pending"])
                self.assertEqual(state["events"][-1]["kind"], kind)
                packet = self.packet()
                self.assertEqual(inspect(packet), [])
                packet["events"][-1]["reported_minimum"] = expected + 1
                self.assertIn("usage", rehash(packet))
