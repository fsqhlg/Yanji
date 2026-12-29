"""Synthetic documents through Uvicorn, real SQLite and a captured fake provider."""

import copy
import json
import unittest
from unittest.mock import patch

import httpx

from scripts.audit import inspect
from scripts.qualifiers import CASES, PROBES, document
from scripts.service import isolated_service
from yanji.context import focus_window
from yanji.contracts import CONTEXT_BYTES, Study, fingerprint
from yanji.grounding import concern
from yanji.model import Model
from yanji.report import bundle, markdown, synthesis_spans
from yanji.runner import Runner
from yanji.store import Store

from .base import Case


def provider(reply):
    return Model(
        "qualifier-fixture",
        "http://127.0.0.1:8032/v1/chat/completions",
        True,
        httpx.MockTransport(reply),
    )


def respond(request, probe, proposal, captured):
    body = json.loads(json.loads(request.content)["messages"][1]["content"])
    captured.append(body["evidence"])
    if not body["plan"]:
        name, args = "plan", {"questions": [probe["field"]]}
    elif not body["queries"]:
        name, args = "search", {"query": probe["field"]}
    elif not body["evidence"]:
        name, args = "read", {"id": "D1"}
    else:
        name, args = "finish", {"claims": [{"text": probe[proposal], "refs": ["D1"]}]}
    fn = {"name": name, "arguments": json.dumps(args)}
    message = {"tool_calls": [{"type": "function", "function": fn}]}
    return httpx.Response(
        200,
        json={
            "choices": [{"message": message, "finish_reason": "tool_calls"}],
            "usage": {"prompt_tokens": 61, "completion_tokens": 18},
        },
    )


def exercise():
    captured = []

    def reply(request):
        return respond(request, probe, proposal, captured)

    model = provider(reply)
    with (
        isolated_service(model=model) as origin,
        httpx.Client(base_url=origin, trust_env=False, timeout=25) as client,
    ):
        for probe, case in zip(PROBES, CASES, strict=True):
            payload = {k: case[k] for k in ("topic", "source", "notes")}
            payload.update(model=True, expected_model=model.identity)
            for proposal, limit in (("bad", CONTEXT_BYTES), ("good", 3360)):
                captured.clear()
                with patch("yanji.context.CONTEXT_BYTES", limit):
                    job = client.post("/jobs?run=true", json=payload).raise_for_status().json()
                    path = "/jobs/" + str(job["id"])
                    wire = client.get(path + "/events").raise_for_status().text
                packet = client.get(path + "/export/json").raise_for_status().json()
                md = client.get(path + "/export/md").raise_for_status().text
                label = client.get(path).raise_for_status().json()["result_label"]
                assert label in md.splitlines()[2]
                if packet["events"][-2].get("guard"):
                    assert label == "归纳提议未通过原文核对"
                    assert "材料未覆盖问题" not in md
                seq = [int(row[4:]) for row in wire.splitlines() if row.startswith("id: ")]
                assert seq == list(range(1, packet["version"] + 1))
                assert not inspect(packet)
                sent = [e["context"] for e in packet["events"] if "usage" in e]
                assert len(captured) == len(sent) == packet["usage"]["calls"]
                source = packet["evidence"][0]
                base = source["offset"] + source["start"]
                for ctx, docs in zip(sent, captured, strict=True):
                    assert ctx["bytes"] <= limit
                    assert len(docs) == len(ctx["spans"])
                    if docs:
                        lo, hi = ctx["spans"]["D1"]
                        assert document(probe)[base + lo : base + hi] == docs[0]["text"]
                lo, hi = sent[-1]["spans"]["D1"]
                visible = captured[-1][0]["text"]
                marker = f"归纳请求原文 [{base + lo}, {base + hi})"
                detected = None
                if packet["end_reason"] == "模型归纳":
                    altered = copy.deepcopy(packet)
                    altered["events"][-2]["context"]["spans"]["D1"][0] += 1
                    del altered["checksum"]
                    altered["checksum"] = fingerprint(altered)
                    detected = "visible-digest" in inspect(altered)
                yield (
                    packet,
                    {
                        "case": case["name"],
                        "proposal": proposal,
                        "outcome": packet["end_reason"],
                        "span_edit_detected": detected,
                        "complete": probe["left"] + probe["right"] in visible,
                        "answer": packet["claims"] == [{"text": probe["good"], "refs": ["D1"]}],
                        "stop": not packet["claims"] and packet["end_reason"] == "材料未覆盖问题",
                        "range": [base + lo, base + hi],
                        "compressed": "focus_evidence" in sent[-1]["stages"],
                        "markdown": marker in md and "\n" + visible + "\n" in md,
                        "calls": len(sent),
                        "events": len(seq),
                    },
                )


class Qualifiers(unittest.TestCase):
    def test_unseen_condition_cannot_authorize_even_a_lucky_guess(self):
        probe = PROBES[0]
        full = probe["left"] + probe["right"]
        for claim in ("bad", "good"):
            docs = [{"id": "D1", "url": "doc", "text": full}]
            result = concern(
                probe["topic"],
                docs,
                [{"text": probe[claim], "refs": ["D1"]}],
                visible={"D1": [0, len(probe["left"])]},
            )
            self.assertEqual(result["check"], "incomplete_scope")

    def test_other_units_and_reverse_revision_order(self):
        def check(query, doc, answer):
            return concern(
                query, [{"id": "D1", "url": "doc", "text": doc}], [{"text": answer, "refs": ["D1"]}]
            )

        q = "厂区的排放上限是多少？"
        raw = "排放上限为 １２ 千克／人。"
        self.assertIsNone(check(q, raw, "排放上限为每人 12 千克。"))
        for unit in ("克/人", "千克", "千克/天", ""):
            self.assertEqual(
                check(q, raw, "排放上限为 12 " + unit + "。")["check"], "unit_mismatch"
            )
        old = "已失效的旧版规定周转周期为 4 天。"
        active = "现行版规定周转周期为 8 天。"
        q = "物料的周转周期是多少？"
        self.assertEqual(
            check(q, active + old, "现行版周转周期为 4 天。")["check"], "wrong_revision"
        )
        self.assertIsNone(check(q, active + old, active))
        self.assertIsNone(check("旧版物料的周转周期是多少？", active + old, old))
        current = "现行版规定周转周期为 4 小时。"
        self.assertIsNone(check(q, old + current, current))
        self.assertEqual(
            check(q, old + current, "现行版周转周期为 4 天。")["check"], "wrong_revision"
        )
        source = "入场费为 8 元。仅适用于会员。"
        negated = "入场费为 8 元，不仅适用于会员。"
        self.assertEqual(check("园区的入场费是多少？", source, negated)["check"], "missing_scope")

    def test_pinned_windows(self):
        self.assertEqual(
            fingerprint(CASES), "d86d9b2e9ac635d179b8a2180e1d513ccd96a430950d57edb3f40bb474a5e53c"
        )
        self.assertEqual(
            fingerprint(PROBES), "06648c923e1cdde7fbadc7f08750eeb219d39c2cb20d7b0fd1aabcf7aa71650d"
        )
        for p in PROBES:
            for width in (96, 128, 340):
                with self.subTest(case=p["name"], width=width):
                    text = document(p, width)
                    cut = focus_window({"text": text}, p["topic"], [p["field"]], width)
                    self.assertEqual(text[cut["start"] : cut["end"]], cut["text"])
                    self.assertLessEqual(len(cut["text"]), width)
                    self.assertIn(p["left"] + p["right"], cut["text"])

    def test_real_http_with_captured_proposals(self):
        for packet, row in exercise():
            with self.subTest(case=row["case"], proposal=row["proposal"]):
                self.assertTrue(row["complete"], row)
                self.assertEqual(row["calls"], 4)
                if row["proposal"] == "bad":
                    self.assertTrue(row["stop"], row)
                    self.assertFalse(row["markdown"])
                    continue
                self.assertTrue(row["answer"] and row["compressed"] and row["markdown"], row)
                self.assertTrue(row["span_edit_detected"])
                invalid = copy.deepcopy(packet)
                probe = next(p for p in PROBES if p["name"] == row["case"])
                invalid["events"][-2]["args"]["claims"][0]["text"] = probe["bad"]
                self.assertIn("visible-qualifiers", inspect(invalid))
                self.assertTrue(synthesis_spans(packet, packet["events"]))
                legacy = copy.deepcopy(packet)
                for event in legacy["events"]:
                    event.get("context", {}).pop("evidence_digest", None)
                    event.pop("evidence_digest", None)
                del legacy["checksum"]
                legacy["checksum"] = fingerprint(legacy)
                self.assertFalse(inspect(legacy))
                self.assertNotIn("归纳请求原文", markdown(legacy))
                self.assertIn("没有可核验", markdown(legacy))


class Checkpoint(Case):
    def setUp(self):
        super().setUp()
        self.sent = []
        model = provider(lambda request: respond(request, PROBES[0], "good", self.sent))
        note = {
            "text": "清册\n```\n<例>\n" + PROBES[0]["good"].replace("，", "。"),
            "title": "测试",
        }
        spec = Study(topic=PROBES[0]["topic"], source="notes", model=True, notes=[note])
        self.job = self.store.create(spec, model.identity, run=True)
        runner = Runner(self.store, model)
        for _ in range(7):
            self.assertTrue(runner.cycle())
        self.assertEqual(self.store.get(self.job)["pending"]["name"], "finish")
        self.command("pause")
        self.store = Store(self.path, self.clock)
        self.runner = Runner(self.store)
        self.command("run")

    def test_restart_and_review_reuse_the_same_literal_span(self):
        with patch("yanji.context.CONTEXT_BYTES", 1):
            state = self.drain()
        self.assertEqual(state["end_reason"], "模型归纳")
        self.store.review(self.job, state["version"], 0, "partial")
        packet = bundle(*self.store.snapshot(self.job))
        self.assertFalse(inspect(packet))
        self.assertEqual(len(self.sent), 4)
        self.assertIn("````\n" + self.sent[-1][0]["text"] + "\n````", markdown(packet))

    def test_changed_span_cannot_execute_after_recovery(self):
        altered = self.store.events(self.job, 0)
        decision = next(e for e in reversed(altered) if e["kind"] == "decision")
        decision["context"]["spans"]["D1"][0] += 1
        with patch.object(self.store, "events", return_value=altered):
            state = self.drain()
        self.assertEqual(state["status"], "failed")
        self.assertFalse(state["claims"])
        self.assertEqual(state["usage"]["calls"], 4)


if __name__ == "__main__":
    print(json.dumps([row for _, row in exercise()], indent=2))
