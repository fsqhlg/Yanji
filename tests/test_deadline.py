"""Real loopback time limits. The only model is a scripted HTTP peer."""

import asyncio
import unittest

from scripts import deadline
from yanji import network


class HTTPDeadlines(unittest.TestCase):
    def test_elapsed_time_includes_headers_and_eof(self):
        rows = deadline.timing()
        self.assertEqual(rows.pop("ok")["outcome"], "complete")
        for name, result in rows.items():
            with self.subTest(path=name):
                self.assertEqual(result["outcome"], "transient")
                # Allow scheduling jitter but reject early network errors and
                # starting another full idle timeout just before EOF.
                self.assertGreaterEqual(result["ms"], 1000 * deadline.TIMEOUT - 60)
                self.assertLess(result["ms"], 1000 * deadline.TIMEOUT + 220)

    def test_timeout_releases_socket_and_worker(self):
        self.assertEqual(deadline.cleanup(), {"closed": True, "received": 1, "extra_threads": 0})
        row = deadline.takeover()
        self.assertFalse(row["first_in_flight"] or row["second_claim"])
        self.assertEqual(row["events"], ["create", "retry"])
        self.assertEqual(row["received"], 1)
        self.assertEqual(row["usage"]["calls"], 1)
        self.assertEqual(row["usage"]["estimated"], row["initial_estimate"])

    def test_cancellation_charges_the_uncertain_call_only_once(self):
        row = deadline.takeover(cancel=True)
        self.assertFalse(row["second_claim"])
        self.assertEqual(row["events"], ["create", "control"])
        self.assertEqual(row["status"], "cancelled")
        self.assertEqual(row["received"], 1)
        self.assertEqual(row["usage"]["calls"], 1)
        self.assertEqual(row["usage"]["estimated"], row["initial_estimate"])

    def test_reopen_respects_reservation_and_attempt_budget(self):
        for mode, count, events in (
            ("ok", 2, ["retry", "decision"]),
            ("limit", 1, ["retry", "limit"]),
            ("fail", 3, ["retry", "retry", "failure"]),
        ):
            with self.subTest(mode=mode):
                row = deadline.takeover(retry=mode)
                self.assertEqual(row["received"], count)
                self.assertEqual(row["events"], ["create", *events])
                usage = row["usage"]
                self.assertEqual(usage["calls"], count)
                without_receipt = count - 1 if mode == "ok" else count
                self.assertEqual(usage["estimated"], row["initial_estimate"] * without_receipt)
                self.assertEqual(
                    (usage["input"], usage["output"]), (86, 24) if mode == "ok" else (0, 0)
                )


class AsyncCancellation(unittest.IsolatedAsyncioTestCase):
    async def test_caller_cancellation_is_not_a_provider_retry(self):
        # A running MCP event loop can cancel its own request before the HTTP deadline.
        with deadline.peer() as (origin, requests, received):
            async with asyncio.timeout(3):
                task = asyncio.create_task(
                    network._request_bytes(origin + "/headers", budget=2, trust_env=False)
                )
                self.assertTrue(await asyncio.to_thread(received.wait, 1))
                task.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await task
            self.assertEqual(requests, ["/headers"])
