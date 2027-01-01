"""Real loopback deadlines for the single project worker. No model or external calls."""

import json
import os
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import httpx

from scripts import deadline
from tests.test_project_deepseek import mock_provider
from yanji import network
from yanji.projects import engine, responses

BODY = json.dumps(
    dict(
        usage=dict(prompt_tokens=21, completion_tokens=6, total_tokens=27),
        choices=[
            dict(finish_reason="stop", message=dict(role="assistant", content='{"answer":"ok"}'))
        ],
    )
).encode()


def _read():
    reader = engine.Reader(single_attempt=True)
    try:
        value = reader.generate("fixture", engine.obj(answer=engine.STR), 24)
        assert value == {"answer": "ok"}
        outcome = "complete"
    except engine.ModelError as exc:
        if "超时" not in str(exc):
            raise
        outcome = "timeout"
    return outcome, reader.calls, reader.tokens


def measure(path):
    with (
        deadline.peer() as (origin, requests, _),
        patch.object(deadline, "RESPONSE", BODY),
        patch.object(engine, "BASE", origin),
        patch.dict(os.environ, YANJI_CODE_MODEL="fixture", YANJI_CODE_KEY=""),
    ):

        def shortened(url, **opts):
            assert url == origin + "/v1/chat/completions"
            assert opts["timeout"] == 120 and not opts["trust_env"]
            return network.request_bytes(
                origin + "/" + path, **(opts | dict(timeout=deadline.TIMEOUT))
            )

        with patch.object(responses, "request_bytes", shortened), ThreadPoolExecutor(1) as pool:
            start = time.monotonic()
            first = pool.submit(_read)
            second = pool.submit(time.monotonic)
            outcome, calls, tokens = first.result(timeout=5)
            elapsed = round((second.result(timeout=1) - start) * 1000)
            assert requests == ["/" + path]
            return dict(ms_until_next=elapsed, outcome=outcome, calls=calls, tokens=tokens)


class ProjectDeadline(unittest.TestCase):
    def test_slow_peer_releases_executor_without_a_second_dispatch(self):
        for path in ("ok", "headers", "chunks", "tail"):
            with self.subTest(path=path):
                row = measure(path)
                self.assertEqual(row["calls"], 1)
                self.assertLess(row["ms_until_next"], 1000 * deadline.TIMEOUT + 220)
                if path == "ok":
                    self.assertEqual((row["outcome"], row["tokens"]), ("complete", 27))
                else:
                    self.assertGreaterEqual(row["ms_until_next"], 1000 * deadline.TIMEOUT - 60)
                    self.assertEqual((row["outcome"], row["tokens"]), ("timeout", 0))

    def test_investigation_does_not_retry_status_or_oversized_data(self):
        for code, content in (
            (503, b"busy"),
            (400, b"bad"),
            (307, b"redirect"),
            (200, b" " * (network.MAX_RESPONSE + 1)),
        ):
            with (
                self.subTest(code=code),
                patch.dict(os.environ, YANJI_CODE_MODEL="fixture", YANJI_CODE_KEY=""),
            ):
                reader = engine.Reader(single_attempt=True)
                reply = httpx.Response(code, content=content)
                with (
                    mock_provider(lambda request, reply=reply: reply),
                    self.assertRaises(engine.ModelError),
                ):
                    reader.generate("fixture", engine.obj(answer=engine.STR), 24)
                self.assertEqual((reader.calls, reader.tokens), (1, 0))

    def test_ordinary_reader_counts_both_attempts_after_one_busy_response(self):
        replies = iter((httpx.Response(503), httpx.Response(200, content=BODY)))
        with (
            patch.dict(os.environ, YANJI_CODE_MODEL="fixture", YANJI_CODE_KEY=""),
            mock_provider(lambda request: next(replies)),
            patch.object(engine.time, "sleep"),
        ):
            reader = engine.Reader()
            self.assertEqual(
                reader.generate("fixture", engine.obj(answer=engine.STR), 24), dict(answer="ok")
            )
            self.assertEqual((reader.calls, reader.tokens), (2, 27))
