"""Check field alignment and distinguish an automatic stop from a model decision."""

import json
from pathlib import Path
from unittest.mock import Mock

from scripts.audit import inspect
from yanji import report
from yanji.contracts import Study
from yanji.grounding import concern
from yanji.runner import Runner

from .base import Case


def check(question, answer, *texts):
    docs = [{"id": f"D{i}", "text": t, "url": str(i)} for i, t in enumerate(texts, 1)]
    return concern(question, docs, [{"text": answer, "refs": [d["id"] for d in docs]}])


class FieldReview(Case):
    def test_unrelated_number_and_real_field(self):
        q = "展馆的客服电话是多少？"
        self.assertEqual(check(q, "17 点闭馆。", "本馆每天 17 点闭馆。")["check"], "missing_field")
        self.assertIsNone(check(q, "请拨 66100660。", "展馆电话为 66100660。"))

    def test_no_numeric_rule_for_paraphrase(self):
        self.assertIsNone(check("画作的作者是谁？", "王露。", "该画由王露创作。"))
        self.assertIsNone(check("展馆的营业时间是什么？", "每天开门。", "我们全年无休。"))

    def test_different_fees_in_different_sentences(self):
        q = "资料的复印费是多少？"
        risk = check(q, "每份 2 元。", "复印费由各分馆另行公布。停车费每小时 2 元。")
        self.assertEqual(risk["check"], "number_outside_field")
        self.assertIsNone(check(q, "每份 2 元。", "复印费每张 ２ 元。停车费每小时 5 元。"))

    def test_identical_metric_with_two_values(self):
        q = "每月交通补贴是多少？"
        issue = check(q, "每月交通补贴 180 元。", "每月交通补贴 180 元。", "每月交通补贴 200 元。")
        self.assertEqual(issue["reason"], "conflict")
        self.assertIsNone(
            check(q, "每月交通补贴 180 元。", "每月交通补贴 180 元。", "夜班补贴每月 200 元。")
        )
        self.assertIsNone(
            check(q, "每月交通补贴 180 元。", "每月交通补贴180元。", "每月交通补贴 180 元。")
        )

    def test_archived_real_responses(self):
        root = Path(__file__).parents[1] / "reports" / "weak-before"
        for name, expected in (
            ("absent", "number_outside_field"),
            ("contact", "missing_field"),
            ("versions", None),
            ("dispute", "conflicting_values"),
        ):
            with self.subTest(name=name):
                packet = json.loads((root / (name + ".json")).read_text("utf-8"))
                issue = concern(packet["topic"], packet["evidence"], packet["claims"])
                self.assertEqual(issue and issue["check"], expected)

    def simulate(self, notes, actions):
        spec = Study(topic="展馆的复印费是多少？", model=True, source="notes", notes=notes)
        self.job = self.store.create(spec, "fixture", run=True)
        model = Mock()
        model.call.side_effect = [
            ("plan", {"questions": ["复印费"]}),
            ("search", {"query": "展馆复印费"}),
            ("read", {"id": "D1"}),
            ("finish", {"claims": [{"text": "每份 2 元。", "refs": ["D1"]}]}),
            *actions,
        ]
        self.runner = Runner(self.store, model)
        state = self.drain()
        self.assertEqual(state["status"], "done")
        packet = report.bundle(*self.store.snapshot(self.job))
        self.assertEqual(inspect(packet), [])
        decision = next(e for e in state["events"] if e.get("guard"))
        self.assertEqual(decision["guard"]["proposed"], "finish")
        return state, decision, packet

    def test_host_converts_unverifiable_value_to_explicit_stop(self):
        state, d, packet = self.simulate(
            [{"title": "展馆复印费", "text": "复印费待定。停车费为 2 元。"}], []
        )
        self.assertEqual(d["tool"], "abstain")
        self.assertEqual(state["claims"], [])
        self.assertIn("没有出现在同一句", state["report"])
        next(e for e in packet["events"] if e.get("guard"))["guard"]["refs"] = ["D8"]
        self.assertIn("guard", inspect(packet))

    def test_read_another_candidate_before_deferring(self):
        state, d, _ = self.simulate(
            [
                {"title": "展馆复印费", "text": "展馆复印费待定。停车费为 2 元。"},
                {"title": "展馆收费表", "text": "展馆复印费每张 5 元。"},
            ],
            [("finish", {"claims": [{"text": "每张 5 元。", "refs": ["D2"]}]})],
        )
        self.assertEqual(d["tool"], "read")
        self.assertEqual(state["report"], "每张 5 元。 [D2]")
