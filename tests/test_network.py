import json
import subprocess
import sys
import unittest
from unittest.mock import Mock, patch

import httpx

from yanji import network
from yanji.contracts import APPROVAL_TTL, Transient, Unavailable
from yanji.mcp_client import checked_results
from yanji.runner import Runner
from yanji.store import Conflict

from .base import Case

DOC = {
    "title": "Example",
    "text": "Durable workflows use checkpoints.",
    "url": "https://arxiv.org/abs/2601.00001",
}
ATOM = b"""<?xml version="1.0"?>
<feed xmlns="http://www.w3.org/2005/Atom"><entry>
<id>http://arxiv.org/abs/2601.00001</id><title>Example</title>
<summary>Durable workflows use checkpoints.</summary></entry></feed>"""


class Approval(Case):
    def setUp(self):
        super().setUp()
        self.provider = Mock(return_value=[DOC])
        self.runner = Runner(self.store, search=self.provider)
        self.create("agent memory", source="arxiv")

    def test_denied_no_outbound(self):
        s = self.drain()
        self.assertEqual(s["status"], "waiting")
        self.provider.assert_not_called()
        self.command("deny")
        self.command("run")
        s = self.drain()
        self.assertEqual(s["status"], "done")
        self.assertEqual(s["end_reason"], "证据不足")
        self.provider.assert_not_called()

    def test_public_probe_can_only_approve_the_exact_fixture(self):
        from scripts.source_check import approved_request

        s = self.drain()
        self.assertEqual(approved_request("arxiv", s)["challenge"], s["pending"]["challenge"])
        self.assertRaises(RuntimeError, approved_request, "wiki", s)
        s["pending"]["args"]["query"] += " other"
        self.assertRaises(RuntimeError, approved_request, "arxiv", s)
        s["pending"]["args"]["query"] = "agent memory"
        s["events"].append({"transport": "MCP"})
        self.assertRaises(RuntimeError, approved_request, "arxiv", s)
        self.provider.assert_not_called()

    def test_expiry_replay_and_valid_approval(self):
        s = self.drain()
        with self.assertRaises(Conflict):
            self.store.command(self.job, "approve", s["version"], "wrong")
        self.clock.now += APPROVAL_TTL
        self.command("approve")
        renewed = self.drain()
        self.assertEqual(renewed["status"], "waiting")
        self.assertNotEqual(renewed["pending"]["challenge"], s["pending"]["challenge"])
        self.command("approve")
        with self.assertRaises(Conflict):
            self.store.command(self.job, "approve", s["version"], s["pending"]["challenge"])
        state = self.drain()
        self.assertEqual(state["status"], "done")
        self.assertEqual(state["evidence"][0]["title"], DOC["title"])
        self.provider.assert_called_once_with("arxiv", "agent memory")

    def test_renewal_is_never_consent_even_with_a_valid_previous_challenge(self):
        from scripts.audit import inspect
        from yanji.report import bundle

        before = self.drain()
        challenge = before["pending"]["challenge"]
        with self.assertRaises(Conflict):
            self.store.command(self.job, "renew", before["version"], "wrong")
        self.command("renew")
        after = self.drain()
        self.assertEqual(after["status"], "waiting")
        self.assertFalse(after["pending"]["approved"])
        self.assertFalse(after["events"][-1]["granted"])
        self.assertNotEqual(challenge, after["pending"]["challenge"])
        self.assertEqual(before["pending"]["binding"], after["pending"]["binding"])
        with self.assertRaises(Conflict):
            self.store.command(self.job, "approve", after["version"], challenge)
        self.provider.assert_not_called()
        self.command("approve")
        self.drain()
        self.provider.assert_called_once_with("arxiv", "agent memory")
        packet = bundle(*self.store.snapshot(self.job))
        self.assertFalse(inspect(packet))
        refresh = next(e for e in packet["events"] if e.get("command") == "renew")
        refresh["granted"] = True
        self.assertIn("consent", inspect(packet))

    def test_renewal_at_exact_expiry_requires_a_separate_approval(self):
        before = self.drain()
        self.clock.now += APPROVAL_TTL
        self.command("renew")
        after = self.drain()
        self.assertEqual(after["pending"]["expires"], self.clock.now + APPROVAL_TTL)
        self.assertEqual(after["status"], "waiting")
        self.assertEqual(after["version"], before["version"] + 1)
        self.command("deny")
        self.assertEqual(self.drain()["status"], "paused")
        self.provider.assert_not_called()

    def test_expired_before_worker(self):
        self.drain()
        self.command("approve")
        self.clock.now += APPROVAL_TTL
        self.assertEqual(self.drain()["status"], "waiting")
        self.provider.assert_not_called()

    def test_cancel_after_claim_before_dispatch_sends_nothing(self):
        self.drain()
        self.command("approve")
        original = self.store.claim()
        self.command("cancel")
        with patch.object(self.store, "claim", return_value=original):
            self.runner.cycle()
        self.assertEqual(self.store.get(self.job)["status"], "cancelled")
        self.provider.assert_not_called()

    def test_expired_worker_cannot_send_an_approved_search(self):
        self.drain()
        self.command("approve")
        original = self.store.claim()
        self.clock.now += self.store.lease_seconds + 1
        with patch.object(self.store, "claim", return_value=original):
            self.runner.cycle()
        self.provider.assert_not_called()
        self.assertEqual(self.drain()["status"], "done")
        self.provider.assert_called_once()

    def test_parameter_substitution_blocked(self):
        self.drain()
        self.command("approve")
        with self.store.connection(write=True) as db:
            db.execute("UPDATE runs SET data=json_set(data,'$.pending.args.query','secret')")
        self.assertEqual(self.drain()["status"], "failed")
        self.provider.assert_not_called()

    def test_retry_after_survives_reclaim(self):
        self.provider.side_effect = [Transient("busy", 8), [DOC]]
        self.drain()
        self.command("approve")
        s = self.drain()
        self.assertEqual(s["due"], self.clock() + 8)
        self.clock.now += 7
        self.assertFalse(self.runner.cycle())
        self.clock.now += 1
        s = self.drain()
        self.assertEqual(s["status"], "done")
        self.assertEqual(sum(e["kind"] == "retry" for e in s["events"]), 1)
        self.assertEqual(len(s["queries"]), 1)

    def test_rate_wait_does_not_reset_attempts(self):
        self.provider.side_effect = Transient("busy")
        self.drain()
        self.command("approve")
        for _ in range(20):
            s = self.drain()
            if s["status"] != "running":
                break
            self.clock.now = s["due"] + 0.1
        self.assertEqual(s["status"], "failed")
        self.assertEqual(self.provider.call_count, 3)
        self.assertIn("throttle", [e["kind"] for e in s["events"]])
        self.command("run")
        self.assertEqual(self.drain()["status"], "waiting")
        self.provider.assert_called()

    def test_retry_after_applies_to_other_jobs(self):
        self.provider.side_effect = Transient("busy", 20)
        self.drain()
        self.command("approve")
        self.drain()
        self.create("other", source="arxiv")
        self.drain()
        self.command("approve")
        s = self.drain()
        self.assertEqual(s["due"], self.clock() + 20)
        self.assertEqual(self.provider.call_count, 1)

    def test_backoff_exhaustion(self):
        self.provider.side_effect = Transient("busy", 4)
        self.drain()
        self.command("approve")
        for _ in range(3):
            self.drain()
            self.clock.now += 6
        self.assertEqual(self.drain()["status"], "failed")
        self.assertEqual(self.provider.call_count, 3)

    def pause_during_request(self, attempt):
        # Simulate process loss after dispatch, before the response is committed.
        class WorkerLost(BaseException):
            pass

        def send(*_):
            if self.provider.call_count < attempt:
                raise Transient("busy", 8)
            if self.provider.call_count == attempt:
                self.command("pause")
                raise WorkerLost
            return [DOC]

        self.provider.side_effect = send
        self.drain()
        self.command("approve")
        for _ in range(attempt - 1):
            self.clock.now = self.drain()["due"] + 1
        with self.assertRaises(WorkerLost):
            self.runner.cycle()
        self.clock.now += self.store.lease_seconds + 1
        self.assertEqual(self.drain()["status"], "paused")
        self.command("run")
        return self.drain()

    def test_pause_during_lost_request_does_not_grant_a_fourth_dispatch(self):
        s = self.pause_during_request(3)
        self.assertEqual(self.provider.call_count, 3)
        self.assertEqual(s["status"], "failed")
        self.assertFalse(s["pending"]["approved"])
        self.command("run")
        self.assertEqual(self.drain()["status"], "waiting")
        self.assertEqual(self.provider.call_count, 3)

    def test_pause_during_second_request_leaves_one_attempt(self):
        from scripts.audit import inspect
        from yanji.report import bundle

        s = self.pause_during_request(2)
        self.assertEqual(s["status"], "done")
        self.assertEqual(self.provider.call_count, 3)
        search = [e for e in s["events"] if e["kind"] == "tool" and e["tool"] == "search"]
        self.assertEqual([e["attempt"] for e in search], [3])
        self.assertEqual(inspect(bundle(*self.store.snapshot(self.job))), [])


class Isolation(unittest.TestCase):
    @unittest.skipUnless(sys.platform == "linux", "Linux seccomp")
    def test_lockdown_fails_closed(self):
        self.assertTrue(network.sandbox_ready())
        result = subprocess.run(
            [sys.executable, "-I", "-S", str(network.PARSE_SCRIPT), "probe"], timeout=4, env={}
        )
        self.assertEqual(result.returncode, 0)

    def test_fail_closed_before_contact(self):
        send = Mock()
        with (
            unittest.mock.patch.object(network, "sandbox_ready", return_value=False),
            self.assertRaises(Unavailable),
        ):
            network.search("wiki", "数据", transport=httpx.MockTransport(send))
        send.assert_not_called()

    @unittest.skipUnless(sys.platform == "linux", "Linux seccomp")
    def test_fixed_hosts_and_xml(self):
        def send(request):
            self.assertEqual(request.url.host, "export.arxiv.org")
            self.assertEqual(request.url.path, "/api/query")
            return httpx.Response(200, content=ATOM)

        self.assertEqual(
            network.search("arxiv", "https://example.org", transport=httpx.MockTransport(send)),
            [DOC],
        )
        self.assertRaises(Unavailable, network.params, "unknown", "example")
        with self.assertRaises(Unavailable):
            network._isolated("arxiv", b"<!DOCTYPE feed>" + ATOM)

    @unittest.skipUnless(sys.platform == "linux", "Linux seccomp")
    def test_wiki_allowlisted_link(self):
        sample = {
            "query": {
                "pages": [
                    {
                        "ns": 0,
                        "pageid": 1,
                        "title": "示例",
                        "extract": "内容",
                        "fullurl": "https://example.org",
                    }
                ]
            }
        }
        result = json.loads(network._isolated("wiki", json.dumps(sample).encode()))
        self.assertEqual(result[0]["url"], "https://zh.wikipedia.org/?curid=1")

    def test_reject_redirect_and_oversize(self):
        for response in (
            httpx.Response(302, headers={"Location": "https://other.invalid"}),
            httpx.Response(200, content=b"x" * (network.MAX_RESPONSE + 1)),
        ):
            send = Mock(return_value=response)
            with self.assertRaises(Unavailable):
                network.request_bytes("https://example.org", transport=httpx.MockTransport(send))
            send.assert_called_once()

    def test_reject_mcp_unexpected_payload(self):
        for item in ({**DOC, "url": "https://untrusted.invalid"}, {**DOC, "instruction": "extra"}):
            self.assertRaises(Unavailable, checked_results, "arxiv", {"documents": [item]})
        self.assertEqual(checked_results("arxiv", {"documents": [DOC]}), [DOC])
