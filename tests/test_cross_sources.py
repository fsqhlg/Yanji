"""Independent development cases. Exercise actual tool schemas, snapshots and audit."""

import json
from copy import deepcopy
from unittest.mock import patch

import httpx

from scripts.audit import inspect
from yanji import agent
from yanji.contracts import Rejected, Study, fingerprint
from yanji.grounding import check_claims
from yanji.report import bundle, markdown
from yanji.retrieval import rank
from yanji.runner import Runner
from yanji.skills import skill
from yanji.store import Store
from yanji.windows import note_chunks

from .base import Case
from .test_qualifiers import provider

TOPIC = "联动巡检"
LONG = {"title": "甲站", "text": "".join("联动巡检。" * 89 + f"{i:04d}。" for i in range(7))}
SHORT = {"title": "乙站", "text": "乙站联动巡检。" * 4 + "乙" * 500}
QUESTION = "展厅的设备租金是多少？"


def rehash(packet):
    del packet["checksum"]
    packet["checksum"] = fingerprint(packet)
    return inspect(packet)


class Sources(Case):
    def setUp(self):
        super().setUp()
        self.requests = []
        self.model = provider(self.reply)
        self.runner = Runner(self.store, self.model)

    def reply(self, request):
        data = json.loads(request.content)
        body = json.loads(data["messages"][1]["content"])
        self.requests.append((body, data["tools"]))
        name, args = self.actions.pop(0)
        if name == "first":
            name, args = "read", {"id": body["options"][0]["id"]}
        if name == "finish":
            args = {"claims": [{"text": args, "refs": [d["id"] for d in body["evidence"]]}]}
        fn = {"name": name, "arguments": json.dumps(args)}
        message = {"tool_calls": [{"type": "function", "function": fn}]}
        return httpx.Response(
            200,
            json={
                "choices": [{"message": message}],
                "usage": {"prompt_tokens": 120, "completion_tokens": 19},
            },
        )

    def packet(self):
        return bundle(*self.store.snapshot(self.job))

    def test_compare_reserves_a_source_without_changing_bm25_or_brief(self):
        inputs = dict(source="notes", notes=[LONG, SHORT])
        docs = note_chunks(Study(topic=TOPIC, **inputs).notes)
        self.assertEqual([d["title"] for d in rank(docs, TOPIC)], ["甲站"] * 7 + ["乙站"])
        self.create(TOPIC, skill="compare", **inputs)
        state = self.drain()
        self.assertEqual([d["id"] for d in state["evidence"]], ["D1", "D6", "D2", "D3"])
        packet = self.packet()
        self.assertEqual(packet["source_coverage"]["cited"], 2)
        self.assertIn("实际引用 2 个", markdown(packet))
        self.assertEqual(inspect(packet), [])
        packet["source_coverage"]["cited"] = 3
        self.assertIn("source-coverage", rehash(packet))
        self.create(TOPIC, **inputs)
        self.assertEqual([d["id"] for d in self.drain()["evidence"]], ["D1", "D2", "D3"])
        packet = self.packet()
        packet.update(skill="compare", guide=skill("compare"))
        self.assertIn("source-coverage", rehash(packet))

    def test_no_second_source_from_a_copy_or_an_unmatched_document(self):
        for text in (LONG["text"], "无关的记录。"):
            self.create(
                TOPIC,
                source="notes",
                skill="compare",
                notes=[LONG, {"title": "乙站", "text": text}],
            )
            self.assertFalse(self.drain()["claims"])
            packet = self.packet()
            self.assertEqual(packet["source_coverage"]["read"], 1)
            self.assertEqual(packet["source_coverage"]["cited"], 0)
            self.assertEqual(inspect(packet), [])

    def test_last_read_is_the_same_in_the_schema_and_execution_after_reopen(self):
        spec = Study(topic=TOPIC, source="notes", notes=[LONG, SHORT], skill="compare", model=True)
        self.job = self.store.create(spec, self.model.identity, run=True)
        self.actions = [("plan", {"questions": [TOPIC]}), ("search", {"query": TOPIC})]
        self.actions += [("first", None)] * 5 + [("finish", "两站均有联动巡检。")]
        for _ in range(12):
            self.assertTrue(self.runner.cycle())
        self.store = Store(self.path, self.clock)
        self.runner = Runner(self.store, self.model)
        state = self.store.get(self.job, internal=True)
        with self.assertRaises(Rejected):
            agent.validate(state, "read", {"id": "D5"})
        self.assertEqual(self.drain()["end_reason"], "模型归纳")
        body, tools = self.requests[-2]
        self.assertEqual([row["id"] for row in body["options"]], ["D6"])
        self.assertEqual(body["options"][0]["source_group"], 2)
        read = next(t["function"] for t in tools if t["function"]["name"] == "read")
        self.assertEqual(read["parameters"]["properties"]["id"]["enum"], ["D6"])
        self.assertEqual(len(self.requests), 8)
        self.assertEqual(inspect(self.packet()), [])
        # Reading two sources is insufficient if the final claims cite only one.
        packet = self.packet()
        packet["claims"][0]["refs"].remove("D6")
        packet.pop("source_coverage")
        self.assertIn("source-coverage", rehash(packet))

    def recalled(self, text, claim):
        seed = self.create(QUESTION, source="notes", notes=[{"title": "展厅", "text": text}])
        self.drain()
        self.store.remember(seed, "D1")
        self.actions = [
            ("plan", {"questions": ["设备租金"]}),
            ("recall", {"query": "设备租金"}),
            ("first", None),
            ("finish", claim),
        ]
        self.job = self.store.create(
            Study(topic=QUESTION, model=True, memory=True), self.model.identity, run=True
        )
        return seed

    def test_recalled_upload_gets_the_same_field_checks_and_keeps_valid_paraphrase(self):
        for text, claim, code in (
            ("设备租金待定。储物费为 16 元。", "设备租金为 16 元。", "number_outside_field"),
            ("设备租金为 16 元/天。", "设备租金为 16 元/小时。", "unit_mismatch"),
            ("设备租金为 16 元。仅适用于会员。", "设备租金为 16 元。", "missing_scope"),
            ("设备租金为 16 元。仅适用于会员。", "设备租金为 16 元。只适用于会员。", None),
        ):
            with self.subTest(code=code):
                self.recalled(text, claim)
                state = self.drain()
                self.assertEqual(state["events"][-2].get("guard", {}).get("check"), code)
                self.assertEqual(bool(state["claims"]), code is None)
                self.assertEqual(state["usage"]["calls"], 4)
                self.assertEqual(inspect(self.packet()), [])
                self.store.forget(self.store.memories()[0]["id"])

    def test_old_pending_recall_rechecked_without_reopening_deleted_note(self):
        seed = self.recalled("设备租金待定。储物费为 16 元。", "设备租金为 16 元。")
        with patch("yanji.runner.grounding.concern", return_value=None):
            for _ in range(7):
                self.assertTrue(self.runner.cycle())
        self.assertIn("visible-qualifiers", inspect(self.packet()))
        self.store.remove(seed, self.store.get(seed)["version"])
        self.assertFalse(self.store.memories())
        self.store = Store(self.path, self.clock)
        self.runner = Runner(self.store, self.model)
        self.assertTrue(self.runner.cycle())
        self.assertEqual(self.packet()["events"][-1]["kind"], "rejected")
        self.assertEqual(len(self.requests), 4)
        self.assertEqual(inspect(self.packet()), [])

    def test_unrelated_bookmark_does_not_change_other_citations(self):
        memory = {
            "id": "D1",
            "text": "设备租金待定。",
            "url": "urn:yanji:" + "a" * 64,
            "origin": "memory",
        }
        library = {
            "id": "D2",
            "text": "每次收费 16 元。",
            "url": "https://example.org/fees",
            "origin": "library",
        }
        claims = [{"text": "设备租金为 16 元。", "refs": ["D2"]}]
        self.assertIsNone(check_claims("library", QUESTION, [memory, library], claims))
        changed = deepcopy(claims)
        changed[0]["refs"].append("D1")
        self.assertEqual(
            check_claims("library", QUESTION, [memory, library], changed)["check"],
            "number_outside_field",
        )
