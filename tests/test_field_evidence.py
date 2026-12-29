"""New synthetic lookups, independent of the frozen experiments."""

import copy
from pathlib import Path
from unittest import skipUnless
from unittest.mock import Mock

from scripts.audit import inspect
from scripts.field_trials import CASES
from yanji import agent, report
from yanji.context import focus_window
from yanji.contracts import Study, decode_object, fingerprint
from yanji.grounding import concern
from yanji.runner import Runner

from .base import Case


def claim(text, ref="D1"):
    return {"text": text, "refs": [ref]}


def risk(claims, texts, *, topic="展厅的维修费是多少？", **options):
    evidence = [{"id": f"D{i}", "url": f"source{i}", "text": t} for i, t in enumerate(texts, 1)]
    return concern(topic, evidence, claims, **options)


class NumericEvidence(Case):
    @skipUnless(
        (Path(__file__).parents[1] / "reports/field-before.json").is_file(),
        "Optional historical evaluation archive",
    )
    def test_offline_receipts_share_cases_and_reconcile_counts(self):
        root = Path(__file__).parents[1] / "reports"
        for stage in ("before", "after"):
            data = decode_object((root / f"field-{stage}.json").read_bytes())
            cases = {item["name"]: fingerprint(item) for item in CASES}
            meta = {"model": "local/qwen3-1.7b", "hybrid": True, "cases": cases}
            self.assertEqual(data["cases"], fingerprint(CASES))
            self.assertEqual(data["model"], meta["model"])
            self.assertIs(data["hybrid"], True)
            meta["implementation"] = data["implementation"]
            self.assertEqual(data["manifest"], fingerprint(meta))
            rows = data["rows"]
            self.assertEqual([r["case"] for r in rows], list(cases))
            self.assertEqual(data["count"], len(rows))
            for row in rows:
                self.assertTrue(row["checks"])
                self.assertEqual(row["passed"], all(row["checks"].values()))
                self.assertEqual(row["usage"]["calls"], len(row["actions"]) + row["retries"])
            self.assertEqual(data["passed"], sum(r["passed"] for r in rows))
            for key in ("calls", "input", "output", "estimated"):
                self.assertEqual(data["usage"][key], sum(r["usage"][key] for r in rows))

    def simulate(self, notes, decisions):
        spec = Study(topic=CASES[0]["topic"], source="notes", notes=notes, model=True)
        self.job = self.store.create(spec, "fixture", run=True)
        model = Mock()
        model.call.side_effect = [
            ("plan", {"questions": ["维修费"]}),
            ("search", {"query": "维修费"}),
            ("read", {"id": "D1"}),
            *decisions,
        ]
        self.runner = Runner(self.store, model)
        self.drain()
        packet = report.bundle(*self.store.snapshot(self.job))
        self.assertEqual(inspect(packet), [])
        return packet

    def test_read_does_not_turn_560_into_5(self):
        entry = CASES[0]["notes"][0]
        packet = self.simulate(
            [entry],
            [
                ("finish", {"claims": [claim("维修费为 5 元。")]}),
                ("finish", {"claims": [claim("维修费为 560 元。")]}),
            ],
        )
        e = packet["evidence"][0]
        self.assertIn("560", e["text"])
        self.assertEqual(entry["text"][e["start"] : e["end"]], e["text"])
        self.assertLessEqual(len(e["text"]), 340)
        self.assertEqual(packet["events"][-3]["kind"], "rejected")
        self.assertEqual(packet["claims"], [claim("维修费为 560 元。")])

    def test_compression_never_invents_a_partial_price_at_either_edge(self):
        for price in ("-1,560.25%", "５６０．３％", "560", "+3.2"):
            for cut in range(1, len(price)):
                for left in (False, True):
                    text = (
                        "甲" * 70 + price + "乙" * 25 + "维修费"
                        if left
                        else "维修费" + "甲" * 30 + price + "乙" * 65
                    )
                    width = (28 + len(price) - cut) if left else (33 + cut)
                    with self.subTest(price=price, cut=cut, left=left):
                        window = focus_window({"text": text}, "维修费", [], width)
                        self.assertEqual(window["text"], text[window["start"] : window["end"]])
                        self.assertLessEqual(len(window["text"]), width)
                        self.assertIn(price, window["text"])

    def test_overlapping_note_chunks_do_not_create_partial_numbers(self):
        text = "甲" * 448 + "3980" + "乙" * 96 + "560.25%" + "丙" * 340
        self.create(topic="收费标准", source="notes", notes=[{"title": "价格", "text": text}])
        docs = self.store.get(self.job, internal=True)["library"]
        self.assertEqual(len(docs), 2)
        for doc in docs:
            self.assertEqual(text[doc["offset"] : doc["offset"] + len(doc["text"])], doc["text"])
            self.assertLessEqual(len(doc["text"]), 550)
            self.assertTrue(agent.quantities(doc["text"]) <= {"3980", "560.25%"})

    def test_ground_each_named_assertion_against_only_its_own_citations(self):
        first = "展厅维修费为 5 元。停车费为 80 元。"
        claims = [claim("维修费为 5 元。"), claim("维修费为 80 元。")]
        self.assertIsNotNone(risk(claims, [first]))
        self.assertIsNone(risk([claims[0], claim("停车费为 80 元。")], [first]))
        second = "停车费为 5 元。"
        issue = risk([claims[0], claim("维修费为 5 元。", "D2")], [first, second])
        self.assertIsNotNone(issue)
        self.assertEqual(issue["refs"], ["D2"])

    def test_parallel_fields_and_continuations(self):
        for source, value in [
            ("展厅维修费未定，停车费为 80 元。", "80"),
            ("维修费为 1 元。停车费为 1,000 元。", "1,000"),
        ]:
            with self.subTest(source=source):
                self.assertIsNotNone(risk([claim("维修费为 " + value + " 元。")], [source]))
        self.assertIsNone(risk([claim("每次 5 元。")], ["维修费按次收取，每次 5 元。"]))
        self.assertIsNone(risk([claim("维修费 1,000 元。")], ["展厅维修费 １，０００ 元。"]))
        self.assertIsNotNone(
            risk(
                [claim("归还期限为 12 天。")],
                ["归还期限尚未确定。登记期限为 12 天。"],
                topic="周转箱的归还期限是多少？",
            )
        )

    def test_omitted_field_is_not_support_for_a_visible_unrelated_number(self):
        text = "停车费为 5 元。维修费为 5 元。"
        self.assertIsNotNone(risk([claim("维修费为 5 元。")], [text], visible={"D1": [0, 9]}))

    def test_stop_report_must_match_the_intent_even_after_rehash(self):
        packet = self.simulate(
            [{"title": "费用", "text": "维修费待定。停车费为 80 元。"}],
            [("finish", {"claims": [claim("维修费为 80 元。")]})],
        )
        self.assertEqual(packet["end_reason"], "材料未覆盖问题")
        for field in ("report", "detail"):
            altered = copy.deepcopy(packet)
            if field == "report":
                altered["report"] = "维修费为八十元。"
            else:
                altered["events"][-2]["guard"]["detail"] = "另一条理由"
            del altered["checksum"]
            altered["checksum"] = fingerprint(altered)
            self.assertTrue(inspect(altered))

    def test_old_read_cannot_authorize_a_price_cut_off_before_restart(self):
        entry = CASES[0]["notes"][0]
        state = {
            "model": True,
            "plan": ["维修费"],
            "topic": CASES[0]["topic"],
            "guide": {"min_sources": 1},
            "invalid": 0,
            "step": 3,
            "candidates": [{"id": "D1", "url": "notes", "text": entry["text"]}],
            "evidence": [{"id": "D1", "url": "notes", "start": 0, "text": entry["text"][:340]}],
            "queries": [],
            "memories": [],
        }
        from yanji.contracts import Rejected

        with self.assertRaisesRegex(Rejected, "数字"):
            agent.validate(state, "finish", {"claims": [claim("维修费为 5 元。")]})

    def test_confusing_a_field_no_longer_hides_behind_a_second_good_claim(self):
        notes = [{"title": "费用", "text": "展厅维修费为 5 元。停车费为 80 元。"}]
        packet = self.simulate(
            notes, [("finish", {"claims": [claim("维修费 5 元。"), claim("维修费 80 元。")]})]
        )
        self.assertEqual(packet["end_reason"], "材料未覆盖问题")
        self.assertFalse(packet["claims"])
        self.assertEqual(packet["events"][-2]["guard"]["refs"], ["D1"])
        self.assertEqual(packet["events"][-1]["tool"], "abstain")
