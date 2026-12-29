import copy
import json
import unittest

from scripts.context_eval import evaluate, fixture
from yanji import agent
from yanji.context import build_context
from yanji.contracts import CONTEXT_BYTES, Rejected, compact


class ContextPressure(unittest.TestCase):
    def test_sentence_break_does_not_erase_the_only_matching_sentence(self):
        from yanji.windows import window

        for prefix, statement, query in [
            ("简报说明。", "巡检记录保留 31 天。", "巡检记录保留多久？"),
            ("Intro. ", "Archive duration is 31 days. ", "archive duration"),
        ]:
            text = "前言📎。" + prefix * 92 + statement + prefix * 92
            for width in (67, 96, 155, 340):
                with self.subTest(query=query, width=width):
                    cut = window({"text": text}, query, width)
                    self.assertIn(statement.strip(), cut["text"])
                    self.assertEqual(cut["text"], text[cut["start"] : cut["end"]])
                    self.assertLessEqual(len(cut["text"]), width)

    def test_round_trip_exact_model_visible_spans(self):
        for fill in ("字", "🧭", "\x01", '"', "\n", "\\"):
            with self.subTest(fill=fill):
                state, needles = fixture(320, fill)
                original = copy.deepcopy(state)
                payload, stats = build_context(state)
                body = json.loads(payload["messages"][1]["content"])
                self.assertEqual(stats["bytes"], len(compact(payload).encode()))
                self.assertLessEqual(stats["bytes"], CONTEXT_BYTES)
                self.assertEqual(body["question"], state["topic"])
                self.assertEqual(stats["tools"], ["finish", "abstain"])
                self.assertEqual(body["recent"][-1], state["observations"][-1])
                self.assertEqual(stats["omitted"], 11 - len(body["recent"]))
                for src, shown, needle in zip(
                    state["evidence"], body["evidence"], needles, strict=True
                ):
                    lo, hi = stats["spans"][src["id"]]
                    self.assertEqual(src["text"][lo:hi], shown["text"])
                    self.assertIn(needle, shown["text"])
                self.assertEqual(state, original)

    def test_number_from_omitted_text_cannot_support_answer(self):
        state, _ = fixture(320, "\x01")
        text = state["evidence"][0]["text"]
        state["evidence"][0]["text"] = "此前 97 天。" + text[8:]
        _, stats = build_context(state)
        self.assertGreater(stats["spans"]["D1"][0], 10)
        args = {"claims": [{"text": "规定保留 97 天。", "refs": ["D1", "D2"]}]}
        self.assertEqual(agent.validate(state, "finish", args)["args"], args)
        with self.assertRaisesRegex(Rejected, "数字"):
            agent.validate(state, "finish", args, visible=stats["spans"])
        args["claims"][0]["text"] = "巡检记录保留 23 天。"
        self.assertTrue(agent.validate(state, "finish", args, visible=stats["spans"]))

    def test_equal_length_baseline_includes_failures(self):
        standard = evaluate()
        harder = evaluate(True)
        for trial in (standard, harder):
            self.assertLessEqual(trial["max_prompt_bytes"], CONTEXT_BYTES)
            self.assertEqual(trial["sentences"], 85)
            self.assertGreaterEqual(trial["focused_matches"], trial["first_200_matches"])
        self.assertGreaterEqual(standard["focused_matches"], standard["prefix_matches"])

    def test_interrogative_heading_does_not_steal_a_matching_statement(self):
        from yanji.context import focus_window

        q = "入馆时还需要门票吗？"
        text = "入馆时还需要门票吗？请咨询。" + "无关段落。" * 50 + "参观入馆不需要门票。"
        cut = focus_window({"text": text}, q, [q], 65)
        self.assertIn("参观入馆不需要门票。", cut["text"])
        self.assertEqual(cut["text"], text[cut["start"] : cut["end"]])
        faq = "如何提交申请？请前往东门领取相关表格。" + "天气晴朗。" * 50
        cut = focus_window({"text": faq}, "提交申请", [], 64)
        self.assertIn("东门", cut["text"])

    def test_extreme_escaping_and_question_overlap(self):
        result = evaluate(True, escaped=True)
        self.assertLessEqual(result["max_prompt_bytes"], CONTEXT_BYTES)
        self.assertGreater(result["focused_matches"], result["prefix_matches"])

    def test_multisource_brief_preserves_separate_attribution(self):
        state, _ = fixture(160)
        state["skill"] = "brief"
        from yanji.skills import skill

        state["guide"] = skill("brief")
        state["topic"] = "如何确认来源并避免误引？"
        self.assertIn("分别引用", build_context(state)[0]["messages"][0]["content"])
        state["topic"] = "怎样确认来源？"
        self.assertNotIn("分别引用", build_context(state)[0]["messages"][0]["content"])
