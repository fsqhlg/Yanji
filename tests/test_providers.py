"""Model responses, fixed endpoints and retry policies. No requests to an external service."""

import asyncio
import importlib.util
import json
import os
import threading
import unittest
from dataclasses import replace
from email.utils import formatdate
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest.mock import Mock, patch

import httpx

from yanji import mcp_client, network
from yanji.contracts import Rejected, Study, Transient, Unavailable, initial
from yanji.model import Model
from yanji.parse_worker import parse
from yanji.skills import skill

from .test_network import ATOM, DOC


def reply(**fields):
    return {
        "choices": [
            {
                "message": {
                    "tool_calls": [
                        {
                            "function": {
                                "name": "plan",
                                "arguments": json.dumps({"questions": ["核对资料"]}),
                            }
                        }
                    ]
                }
            }
        ],
        **fields,
    }


class ProviderBoundary(unittest.TestCase):
    def setUp(self):
        self.model = Model("local-only", "http://127.0.0.1:8032/v1/chat/completions", True)
        self.state = initial(
            Study(topic="核对信息", model=True), self.model.identity, skill("brief"), [], []
        )

    def test_identity_must_match_before_dispatch(self):
        send = Mock()
        other = replace(self.model, name="other", transport=httpx.MockTransport(send))
        with self.assertRaisesRegex(Unavailable, "变更"):
            other.call(self.state, {})
        self.assertRaises(
            Unavailable, self.model.call, self.state, {}, reserve=lambda estimate: False
        )
        send.assert_not_called()

    def test_loopback_model_bypasses_an_environment_proxy(self):
        paths = []

        class Receiver(BaseHTTPRequestHandler):
            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                paths.append((self.path, self.headers.get("Authorization")))
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps(reply()).encode())

            def log_message(self, *args):
                pass

        with HTTPServer(("127.0.0.1", 0), Receiver) as server:
            # Use the same loopback socket to observe the difference between a
            # direct request (relative path) and an HTTP proxy (absolute URI).
            origin = f"http://127.0.0.1:{server.server_port}"
            worker = threading.Thread(target=server.serve_forever, args=(0.02,))
            worker.start()
            try:
                with patch.dict(
                    os.environ, {"http_proxy": origin, "RESEARCH_API_KEY": "unused"}, clear=True
                ):
                    model = replace(self.model, url=origin + "/v1/chat/completions")
                    self.assertEqual(model.call(self.state, {})[0], "plan")
            finally:
                server.shutdown()
                worker.join()
        self.assertEqual(paths, [("/v1/chat/completions", None)])

    def test_configured_local_takes_precedence_over_remote(self):
        with patch.dict(
            os.environ,
            {
                "RESEARCH_API_KEY": "private-value",
                "YANJI_LOCAL_MODEL": "1",
                "RESEARCH_MODEL": "local-only",
            },
        ):
            self.assertEqual(self.model, Model.configured())
            os.environ.pop("YANJI_LOCAL_MODEL")
            configured = Model.configured()
            self.assertFalse(configured.local)
            self.assertEqual(configured.url, "https://api.openai.com/v1/chat/completions")
            self.assertNotIn("private-value", str(configured))
            self.state["model_id"] = configured.identity
            handler = Mock(return_value=httpx.Response(200, json=reply()))
            remote = replace(configured, transport=httpx.MockTransport(handler))
            metrics = {}
            remote.call(self.state, metrics)
            self.assertEqual(
                handler.call_args.args[0].headers["authorization"], "Bearer private-value"
            )
            self.assertNotIn("private-value", str(metrics))
            os.environ.pop("RESEARCH_API_KEY")
            self.assertRaises(Unavailable, remote.call, self.state, {})
            handler.assert_called_once()
            self.assertIsNone(Model.configured())

    def test_malformed_reply_is_rejected_and_unmetered_request_still_counts(self):
        for item in (
            b"no json",
            b'{"choices":[]}',
            b'{"choices":[{"message":{"tool_calls":[]}}]}',
            b'{"choices":[{"message":{"tool_calls":[{},{}]}}]}',
        ):
            with self.subTest(item=item):
                metrics = {}
                m = replace(
                    self.model,
                    transport=httpx.MockTransport(
                        Mock(return_value=httpx.Response(200, content=item))
                    ),
                )
                self.assertRaises(Rejected, m.call, self.state, metrics)
                self.assertEqual(metrics["usage"]["calls"], 1)
                self.assertGreater(metrics["usage"]["estimated"], 0)

    def test_nonsensical_meter_is_never_a_refund(self):
        for value in (-1, True, "0", 10**8):
            data = reply(usage={"prompt_tokens": value, "completion_tokens": 0})
            m = replace(
                self.model,
                transport=httpx.MockTransport(Mock(return_value=httpx.Response(200, json=data))),
            )
            metrics = {}
            m.call(self.state, metrics)
            self.assertGreater(metrics["usage"]["estimated"], 0)
            self.assertEqual(metrics["usage"]["input"], 0)

    def test_only_one_complete_non_refused_function_call_can_propose_an_action(self):
        for field, value in (
            ("finish_reason", "length"),
            ("finish_reason", "content_filter"),
            ("refusal", "private-value"),
            ("role", "user"),
            ("type", "custom"),
            ("choices", "multiple"),
            ("arguments", '{"questions":["first"],"questions":["second"]}'),
            ("arguments", '{"questions":[NaN]}'),
            ("arguments", '{"questions":[1e999]}'),
            ("arguments", "[]"),
            ("arguments", "[" * 1100 + "]" * 1100),
        ):
            with self.subTest(field=field, value=str(value)[:40]):
                data = reply(usage={"prompt_tokens": 180, "completion_tokens": 22})
                choice = data["choices"][0]
                message = choice["message"]
                tool = message["tool_calls"][0]
                if field == "choices":
                    data["choices"].append(choice)
                elif field == "finish_reason":
                    choice[field] = value
                elif field == "arguments":
                    tool["function"][field] = value
                elif field == "type":
                    tool[field] = value
                else:
                    message[field] = value
                m = replace(
                    self.model,
                    transport=httpx.MockTransport(
                        Mock(return_value=httpx.Response(200, json=data))
                    ),
                )
                metrics = {}
                failure = (
                    Unavailable if field == "refusal" or value == "content_filter" else Rejected
                )
                with self.assertRaises(failure) as denied:
                    m.call(self.state, metrics)
                self.assertEqual(
                    metrics["usage"], {"input": 180, "output": 22, "calls": 1, "estimated": 0}
                )
                self.assertNotIn("private-value", str(denied.exception) + str(metrics))

    def test_provider_error_or_competing_legacy_call_cannot_authorize_a_tool(self):
        for error, legacy, expected in (
            ({"message": "private-body"}, None, Unavailable),
            (None, {"name": "plan", "arguments": "{}"}, Rejected),
            (None, None, None),
        ):
            with self.subTest(error=error, legacy=legacy):
                data = reply(error=error, usage={"prompt_tokens": 70, "completion_tokens": 9})
                data["choices"][0]["message"]["function_call"] = legacy
                model = replace(
                    self.model,
                    transport=httpx.MockTransport(
                        Mock(return_value=httpx.Response(200, json=data))
                    ),
                )
                metrics = {}
                if expected:
                    with self.assertRaises(expected) as blocked:
                        model.call(self.state, metrics)
                    self.assertNotIn("private-body", str(blocked.exception) + str(metrics))
                else:
                    self.assertEqual(model.call(self.state, metrics)[0], "plan")
                self.assertEqual(
                    metrics["usage"], {"input": 70, "output": 9, "calls": 1, "estimated": 0}
                )

    def test_duplicate_envelope_keys_do_not_pick_a_call_or_a_meter(self):
        encoded = json.dumps(reply())
        body = '{"choices":[], "usage":{"prompt_tokens":1,"completion_tokens":1},' + encoded[1:]
        model = replace(
            self.model,
            transport=httpx.MockTransport(Mock(return_value=httpx.Response(200, content=body))),
        )
        metrics = {}
        with self.assertRaises(Rejected):
            model.call(self.state, metrics)
        self.assertGreater(metrics["usage"]["estimated"], 0)


class SourceBoundary(unittest.TestCase):
    def test_retry_after_http_date_and_invalid_header(self):
        with patch("yanji.network.time.time", return_value=1800000000):
            response = httpx.Response(
                429, headers={"Retry-After": formatdate(1800000021, usegmt=True)}
            )
            with self.assertRaises(Transient) as failure:
                network.status_check(response)
            self.assertEqual(failure.exception.delay, 21)
        bad = httpx.Response(503, headers={"Retry-After": "unavailable"})
        self.assertRaises(Unavailable, network.status_check, bad)
        self.assertRaises(Unavailable, network.params, "arxiv", "汉字")

    def test_timeout_is_transient_and_encoded_data_is_rejected(self):
        url = "https://source.invalid"
        self.assertRaises(
            Transient,
            network.request_bytes,
            url,
            transport=httpx.MockTransport(Mock(side_effect=httpx.ReadTimeout("timeout"))),
        )
        response = httpx.Response(
            200, headers={"Content-Encoding": "gzip"}, stream=httpx.ByteStream(b"")
        )
        self.assertRaises(
            Unavailable,
            network.request_bytes,
            url,
            transport=httpx.MockTransport(Mock(return_value=response)),
        )

    def test_parser_preserves_only_selected_fields(self):
        self.assertEqual(list(parse("arxiv", ATOM)), [DOC])
        data = {
            "query": {
                "pages": [
                    {"pageid": 4, "ns": 0, "title": "test", "extract": "text", "index": 1},
                    {"pageid": 5, "ns": 1, "index": 0},
                ]
            }
        }
        docs = list(parse("wiki", json.dumps(data).encode()))
        self.assertEqual(
            docs, [{"title": "test", "text": "text", "url": "https://zh.wikipedia.org/?curid=4"}]
        )
        for source, body in (
            ("wiki", b'{"error":"bad"}'),
            ("wiki", b"\x00"),
            ("arxiv", b"<other/>"),
            ("arxiv", b"<!DOCTYPE feed>"),
            ("other", b""),
        ):
            with self.assertRaises(ValueError):
                list(parse(source, body))

    def test_mcp_failure_does_not_become_a_successful_empty_search(self):
        for data, error in [
            ({"documents": [], "retry_after": 11}, Transient),
            ({"documents": [], "blocked": True}, Unavailable),
            ({"documents": [DOC]}, Unavailable),
            ({"documents": [{**DOC, "url": "http://source.invalid"}]}, Unavailable),
        ]:
            self.assertRaises(error, mcp_client.checked_results, "wiki", data)
        self.assertRaises(Unavailable, mcp_client.search, "unknown", "abc")
        for issue, error in [(TimeoutError(), Transient), (RuntimeError(), Unavailable)]:
            with patch("yanji.mcp_client.invoke", side_effect=issue):
                self.assertRaises(error, mcp_client.search, "wiki", "abc")

    @unittest.skipUnless(importlib.util.find_spec("mcp"), "optional MCP SDK")
    def test_local_server_maps_provider_failures(self):
        from yanji.mcp_server import search_arxiv, search_library, search_wiki

        self.assertTrue(search_library("工具调用").documents)
        with patch(
            "yanji.network.search_async",
            side_effect=[Transient("retry", 12), Unavailable("offline"), [DOC]],
        ):
            self.assertEqual(asyncio.run(search_wiki("test")).retry_after, 12)
            self.assertTrue(asyncio.run(search_wiki("test")).blocked)
            self.assertEqual(asyncio.run(search_arxiv("test")).documents, [DOC])
