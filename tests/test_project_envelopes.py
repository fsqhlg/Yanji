"""The same scripted response passes through both project readers, without sockets."""

import json
import os
import unittest
from unittest.mock import patch

import httpx

from tests.test_project_deepseek import KEY, MODEL, mock_provider
from yanji.projects import deepseek, engine

USAGE = dict(prompt_tokens=21, completion_tokens=6, total_tokens=27)
ACTION = dict(tool="find_references", arg="ack", purpose="核对确认语句")
SCHEMA = engine.obj(tool=engine.options("find_references"), arg=engine.STR, purpose=engine.STR)


def response(*, usage=USAGE, count=1, reason="stop", index=0, **fields):
    message = dict(role="assistant", content=json.dumps(ACTION)) | fields
    choice = dict(index=index, finish_reason=reason, message=message)
    return json.dumps(dict(usage=usage, choices=[choice] * count))


class Envelopes(unittest.TestCase):
    def check(self, raw, *, charged=27, accepted=False, local_only=False):
        for name in ("local",) if local_only else ("local", "cloud"):
            with (
                self.subTest(channel=name),
                patch.dict(os.environ, YANJI_CODE_MODEL="offline", YANJI_CODE_KEY=""),
            ):
                reader = (
                    engine.Reader(single_attempt=True)
                    if name == "local"
                    else deepseek.DeepSeekReader(MODEL, key=KEY, max_calls=1)
                )
                counter = []

                def send(request, counter=counter):
                    counter.append(1)
                    return httpx.Response(200, content=raw.encode())

                with mock_provider(send):
                    if accepted:
                        self.assertEqual(reader.generate("test", SCHEMA, 32), ACTION)
                    else:
                        with self.assertRaises(engine.ModelError) as exc:
                            reader.generate("test", SCHEMA, 32)
                        self.assertNotIn("hidden", str(exc.exception))
                self.assertEqual((len(counter), reader.calls, reader.tokens), (1, 1, charged))

    def test_single_complete_text_action_and_total_only_compatibility(self):
        self.check(response(), accepted=True)
        self.check(response(usage={"total_tokens": 27}), accepted=True, local_only=True)
        self.check(response(tool_calls=[], refusal=None), accepted=True)

    def test_ambiguous_choices_and_messages_do_not_authorize_actions(self):
        for args in (
            dict(count=2),
            dict(count=0),
            dict(index=1),
            dict(role="user"),
            dict(refusal="hidden"),
            dict(reason="length"),
            dict(reason="content_filter"),
            dict(reason=None),
            dict(function_call={"name": "hidden"}),
            dict(tool_calls=[{}]),
            dict(content='{"tool":"hidden",' + json.dumps(ACTION)[1:]),
            dict(content=json.dumps(ACTION | {"purpose": chr(0xD800)})),
        ):
            with self.subTest(fields=list(args)):
                self.check(response(**args))

    def test_ambiguous_receipt_does_not_invent_a_token_count(self):
        raw = response()
        for key in ("choices", "content", "total_tokens"):
            self.check(raw.replace(f'"{key}":', f'"{key}":null,"{key}":', 1), charged=0)
        for usage in (
            dict(total_tokens=-9),
            dict(total_tokens=False),
            USAGE | dict(prompt_tokens=-1, total_tokens=5),
            USAGE | dict(total_tokens=28),
            USAGE | dict(completion_tokens=33, total_tokens=54),
            USAGE | dict(total_tokens=None),
        ):
            with self.subTest(usage=usage):
                self.check(response(usage=usage), charged=0)
