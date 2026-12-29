"""A prior worker's pending decision may fail the current evidence check on restart."""

from copy import deepcopy
from unittest.mock import patch

from scripts.audit import inspect
from yanji.contracts import Study, fingerprint
from yanji.report import bundle, synthesis_spans
from yanji.runner import Runner
from yanji.store import LEASE, Store

from .base import Case
from .test_qualifiers import provider, respond
from .test_scope_edges import FACT, INLINE, QUESTION


class ScopeRecovery(Case):
    def setUp(self):
        super().setUp()
        self.sent = []
        self.probe = {"field": "携带限额", "proposal": FACT + "。"}
        self.model = provider(lambda req: respond(req, self.probe, "proposal", self.sent))
        spec = Study(
            topic=QUESTION, source="notes", model=True, notes=[{"title": "说明", "text": INLINE}]
        )
        self.job = self.store.create(spec, self.model.identity, run=True)
        runner = Runner(self.store, self.model)
        # Simulate only the earlier decision policy. Keep the original request,
        # tool parsing, meter, context receipt and SQLite commits.
        with patch("yanji.runner.grounding.concern", return_value=None):
            for _ in range(7):
                self.assertTrue(runner.cycle())
        self.assertEqual(self.store.get(self.job)["pending"]["name"], "finish")
        self.command("pause")
        self.store = Store(self.path, self.clock)
        self.runner = Runner(self.store, self.model)
        self.command("run")

    def packet(self):
        return bundle(*self.store.snapshot(self.job))

    def test_rejected_before_execution(self):
        self.assertIn("visible-qualifiers", inspect(self.packet()))
        self.assertTrue(self.runner.cycle())
        blocked = self.packet()
        self.assertEqual(blocked["events"][-1]["kind"], "rejected")
        self.assertFalse(blocked["claims"])
        self.assertEqual(len(self.sent), 4)
        self.assertEqual(inspect(blocked), [])
        self.drain()
        packet = self.packet()
        self.assertFalse(packet["claims"])
        self.assertEqual(packet["usage"]["calls"], 5)
        self.assertEqual(inspect(packet), [])
        for key, value in (("phase", "decide"), ("evidence_digest", "wrong"), ("step", 12)):
            changed = deepcopy(packet)
            changed["events"][-3][key] = value
            del changed["checksum"]
            changed["checksum"] = fingerprint(changed)
            self.assertIn("visible-qualifiers", inspect(changed))
        del packet["events"][-3]["evidence_digest"]
        self.assertIn("visible-qualifiers", inspect(packet))

    def test_lost_act_lease_does_not_hide_the_veto(self):
        state, _, _ = self.store.claim()
        self.assertEqual(state["phase"], "act")
        self.clock.now += LEASE + 1
        self.drain()
        packet = self.packet()
        self.assertFalse(packet["claims"])
        self.assertEqual(inspect(packet), [])
        for key, value in (("step", 19), ("tool", "finish"), ("usage", {}), ("unconfirmed", True)):
            changed = deepcopy(packet)
            lost = next(e for e in changed["events"] if e["kind"] == "expired")
            lost[key] = value
            del changed["checksum"]
            changed["checksum"] = fingerprint(changed)
            self.assertIn("visible-qualifiers", inspect(changed))

    def test_redecided_claim_must_have_its_own_receipt(self):
        self.probe["proposal"] = INLINE
        self.drain()
        packet = self.packet()
        self.assertEqual(packet["claims"], [{"text": INLINE, "refs": ["D1"]}])
        self.assertEqual(packet["usage"]["calls"], len(self.sent))
        self.assertEqual(len(self.sent), 5)
        self.assertEqual(inspect(packet), [])
        self.assertTrue(synthesis_spans(packet, packet["events"]))
        for usage in (None, {}, {"calls": True}, {"calls": 0}):
            events = deepcopy(packet["events"])
            events[-2]["usage"] = usage
            self.assertFalse(synthesis_spans(packet, events))
        packet["events"][-2]["args"]["claims"][0]["text"] = FACT + "。"
        self.assertIn("visible-qualifiers", inspect(packet))

    def test_executed_unsupported_decision_stays_flagged(self):
        with patch("yanji.runner.grounding.concern", return_value=None):
            self.drain()
        packet = self.packet()
        self.assertTrue(packet["claims"])
        self.assertIn("visible-qualifiers", inspect(packet))
