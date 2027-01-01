"""Offline tests for cloud request visibility, limits and response validation."""

import json
import unittest
from unittest.mock import patch

import httpx

from yanji.projects.deepseek import (
    MODEL_IDS,
    DeepSeekError,
    DeepSeekReader,
    build_payload,
    prompt_size,
)
from yanji.projects.engine import ID, STR, arr, obj, options

KEY = "sk-placeholder-for-offline-test"
MODEL = MODEL_IDS[0]
PROMPT = "订单取消后库存会恢复吗？"
SCHEMA = obj(
    action=options("read", "finish"),
    items=arr(obj(ref=ID, title=STR), 1, 2),
)
ANSWER = {"action": "read", "items": [{"ref": "S11", "title": "取消订单"}]}


def completion(content, *, reason="stop", used_in=21, used_out=6):
    return httpx.Response(
        200,
        json={
            "choices": [
                {
                    "finish_reason": reason,
                    "message": {"content": content, "reasoning_content": "不可保存的推理"},
                }
            ],
            "usage": {
                "prompt_tokens": used_in,
                "completion_tokens": used_out,
                "total_tokens": used_in + used_out,
            },
        },
    )


def mock_provider(handler):
    """Intercept the transport while keeping the real deadline and response checks."""
    original = httpx.AsyncClient

    def client(**kwargs):
        assert kwargs["trust_env"] is False and kwargs["follow_redirects"] is False
        assert kwargs["timeout"] is not None
        kwargs["transport"] = httpx.MockTransport(handler)
        return original(**kwargs)

    return patch.object(httpx, "AsyncClient", side_effect=client)


class DeepSeekTests(unittest.TestCase):
    def setUp(self):
        self.requests = []
        self.response = completion(json.dumps(ANSWER))

        def handler(request):
            self.requests.append(request)
            if isinstance(self.response, Exception):
                raise self.response
            return self.response

        self.enterContext(mock_provider(handler))

    def test_preview_matches_actual_request_and_excludes_key(self):
        for model in MODEL_IDS:
            reader = DeepSeekReader(model, key=KEY)
            preview = build_payload(model, PROMPT, SCHEMA, 30)
            self.assertEqual(reader.generate(PROMPT, SCHEMA, 30), ANSWER)
            request = self.requests[-1]
            self.assertEqual(str(request.url), "https://api.deepseek.com/chat/completions")
            self.assertEqual(request.method, "POST")
            self.assertEqual(request.headers["accept-encoding"], "identity")
            self.assertEqual(request.extensions["timeout"]["connect"], 10)
            self.assertEqual(request.extensions["timeout"]["read"], 90)
            self.assertEqual(request.headers["authorization"], f"Bearer {KEY}")
            self.assertEqual(json.loads(request.content), preview)
            self.assertNotIn(KEY.encode(), request.content)
            self.assertNotIn(KEY, str(vars(reader)))
            self.assertNotIn("不可保存的推理", str(vars(reader)))
            self.assertEqual(preview["model"], model)
            self.assertEqual(preview["thinking"], {"type": "disabled"})
            self.assertEqual(preview["response_format"], {"type": "json_object"})
            self.assertEqual(preview["max_tokens"], 30)
            system, user = preview["messages"]
            self.assertIn(json.dumps(SCHEMA, separators=(",", ":")), system["content"])
            self.assertIn("示例", system["content"])
            self.assertEqual(user, {"role": "user", "content": PROMPT})
            self.assertEqual(reader.prompt_bytes, len((system["content"] + PROMPT).encode()))
            self.assertEqual(
                (reader.calls, reader.tokens, reader.input_tokens, reader.output_tokens),
                (1, 27, 21, 6),
            )

    def test_invalid_config_is_rejected_locally(self):
        for model, key in [
            (MODEL, ""),
            (MODEL, " "),
            (MODEL, "a\r\nb"),
            ("https://example.org", KEY),
        ]:
            with self.assertRaises(DeepSeekError):
                DeepSeekReader(model, key=key)
        with self.assertRaises(DeepSeekError):
            build_payload("unknown", PROMPT, SCHEMA, 20)
        reader = DeepSeekReader(MODEL, key=KEY)
        for limit in [False, -1, 0, 1.5]:
            with self.assertRaises(DeepSeekError):
                reader.generate(PROMPT, SCHEMA, limit)
        self.assertFalse(self.requests)

    def test_rejects_ambiguous_or_sensitive_json(self):
        for content in [
            '{"question":"one","question":"two"}',
            json.dumps({"question": KEY}).replace("sk-", r"\u0073k-"),
            r'{"question":"\ud800"}',
        ]:
            self.response = completion(content)
            reader = DeepSeekReader(MODEL, key=KEY)
            with self.assertRaises(DeepSeekError) as failure:
                reader.generate(PROMPT, obj(question=STR), 12)
            self.assertNotIn(KEY, str(failure.exception))

    def test_truncation_discards_even_valid_looking_prefix(self):
        from yanji.projects.deepseek import InvalidOutput

        self.response = completion('{"question":"ok"}', reason="length")
        reader = DeepSeekReader(MODEL, key=KEY)
        with self.assertRaises(InvalidOutput):
            reader.generate(PROMPT, obj(question=STR), 30)
        self.assertEqual((reader.calls, reader.tokens), (1, 27))

    def test_preflight_limits_are_cumulative(self):
        size = prompt_size(build_payload(MODEL, PROMPT, SCHEMA, 12))
        for config in [{"max_calls": 1}, {"max_prompt_bytes": size}, {"max_output_tokens": 17}]:
            self.requests.clear()
            reader = DeepSeekReader(MODEL, key=KEY, **config)
            reader.generate(PROMPT, SCHEMA, 12)
            with self.assertRaises(DeepSeekError):
                reader.generate(PROMPT, SCHEMA, 12)
            self.assertEqual(len(self.requests), 1)
            self.assertEqual(
                (reader.calls, reader.prompt_bytes, reader.output_tokens), (1, size, 6)
            )
        reader = DeepSeekReader(MODEL, key=KEY, max_output_tokens=18)
        for _ in range(2):
            reader.generate(PROMPT, SCHEMA, 12)
        self.assertEqual((reader.tokens, reader.prompt_bytes), (54, 2 * size))

    def test_failure_is_safe_and_never_retried(self):
        private = f"remote-content {KEY}"
        for response in [
            httpx.ReadTimeout(private),
            httpx.ConnectError(private),
            httpx.Response(307, headers={"Location": "https://example.org"}),
            *(httpx.Response(status, text=private) for status in (400, 401, 402, 403, 429, 503)),
            httpx.Response(200, text=private),
            httpx.Response(200, json={"choices": []}),
            completion("{}", used_out=99),
        ]:
            self.requests.clear()
            self.response = response
            reader = DeepSeekReader(MODEL, key=KEY, max_output_tokens=12)
            with self.assertRaises(DeepSeekError) as failure:
                reader.generate(PROMPT, SCHEMA, 12)
            self.assertNotIn(KEY, str(failure.exception))
            self.assertNotIn("remote-content", str(failure.exception))
            with self.assertRaisesRegex(DeepSeekError, "预算"):
                reader.generate(PROMPT, SCHEMA, 1)
            self.assertEqual((len(self.requests), reader.calls, reader.tokens), (1, 1, 0))

    def test_rejects_invalid_answers_but_counts_charged_tokens(self):
        bad = [
            {},
            [],
            {**ANSWER, "unexpected": "extra"},
            {**ANSWER, "action": "execute"},
            {**ANSWER, "items": []},
            {**ANSWER, "items": ANSWER["items"] * 3},
            {**ANSWER, "items": [{"ref": "S0", "title": "invalid"}]},
            {**ANSWER, "items": [{"ref": "S10", "title": 42}]},
            {**ANSWER, "items": [{"ref": "S10"}]},
        ]
        for response in [
            completion("", reason="length"),
            completion(""),
            completion("remote-content"),
            *(completion(json.dumps(answer)) for answer in bad),
        ]:
            self.response = response
            reader = DeepSeekReader(MODEL, key=KEY)
            with self.assertRaises(DeepSeekError) as failure:
                reader.generate(PROMPT, SCHEMA, 12)
            self.assertNotIn("remote-content", str(failure.exception))
            self.assertEqual((reader.calls, reader.tokens), (1, 27))
