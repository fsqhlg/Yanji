import hashlib
import json
import unittest
from unittest.mock import patch

from scripts import pairs, signal_eval
from yanji.relevance import overlap, weak_match


def article(n):
    sentence = "桥梁修复共耗时 23 天。"
    context = sentence + "复核桥梁修复记录时要先核查时间和签字情况。" * 3
    question = {
        "id": "sample-" + str(n),
        "question": "桥梁修复用了几天？",
        "answers": [{"text": "23 天", "answer_start": context.index("23")}],
    }
    return {"title": str(n), "paragraphs": [{"context": context, "qas": [question]}]}


class PairedEvaluation(unittest.TestCase):
    def test_sentence_flag_uses_unique_terms_and_a_strict_threshold(self):
        question = "甲乙丙丁戊己庚辛壬癸"
        self.assertEqual(overlap(question, "甲乙。乙丙。甲乙。"), (1, 9))
        self.assertEqual(weak_match(question, "甲乙。乙丙。"), {"matched": 1, "terms": 9})
        self.assertIsNone(weak_match(question, "甲乙丙。"))
        self.assertIsNone(weak_match("？", "无可比词项"))
        self.assertEqual(overlap("Ａbc abc de", "De ABC"), (2, 2))

    def test_auc_ties_and_no_threshold_selection_on_the_holdout(self):
        result = signal_eval.summarize([(1, 0), (0, 0)], 0.5)
        self.assertEqual(result["roc_auc"], 0.75)
        self.assertEqual((result["full_flagged"], result["cut_flagged"]), (1, 2))
        self.assertRaises(ValueError, signal_eval.evaluate, b"", "holdout", compare=True)

    def test_selection_is_deterministic_disjoint_and_removes_sentence(self):
        data = json.dumps({"data": [article(i) for i in range(8)]}).encode()
        self.assertRaises(ValueError, pairs.select, data, "explore")
        with patch.object(pairs, "DATA_SHA", hashlib.sha256(data).hexdigest()):
            left = pairs.select(data, "explore")
            right = pairs.select(data, "holdout")
            self.assertEqual(left, pairs.select(data, "explore"))
        self.assertEqual(len(left), len(right))
        self.assertEqual(len({case["name"] for case in left + right}), 16)
        for full, cut in zip(left[::2], left[1::2], strict=True):
            self.assertEqual(full["topic"], cut["topic"])
            self.assertIn("耗时 23 天", full["notes"][0]["text"])
            self.assertNotIn("耗时", cut["notes"][0]["text"])
            self.assertNotIn("23", cut["notes"][0]["text"])
            self.assertNotIn("checks", cut)

    def test_duplicate_or_leaking_answer_and_incorrect_offsets_are_excluded(self):
        for change in ("duplicate", "question", "offset", "width", "length"):
            sample = article(0)
            paragraph = sample["paragraphs"][0]
            qa = paragraph["qas"][0]
            if change == "duplicate":
                paragraph["context"] += "23 天"
            elif change == "question":
                qa["question"] += "23天"
            elif change == "width":
                paragraph["context"] += "２３天"
            elif change == "length":
                paragraph["context"] += "长" * 340
            else:
                qa["answers"][0]["answer_start"] = 0
            self.assertEqual(list(pairs.examples(sample)), [], change)

    def test_excerpts_and_failed_jobs_are_not_answers_or_stops(self):
        packet = {"status": "done", "end_reason": "模型归纳", "claims": [{"text": "共２３天。"}]}
        self.assertEqual(pairs.outcome(packet, "23 天"), "span")
        self.assertEqual(pairs.outcome(packet, "40天"), "other")
        packet["end_reason"] = "步骤上限"
        self.assertEqual(pairs.outcome(packet, "23天"), "excerpt")
        packet.update(claims=[], events=[{}, {}], end_reason="材料未覆盖问题")
        self.assertEqual(pairs.outcome(packet, "23天"), "abstain")
        packet["events"][-2]["guard"] = {"check": "missing_field"}
        self.assertEqual(pairs.outcome(packet, "23天"), "guard")
        packet["status"] = "failed"
        self.assertEqual(pairs.outcome(packet, "23天"), "failed")

    def test_pair_success_requires_the_same_question(self):
        base = {"calls": 7, "input": 100, "output": 20, "estimated": 0}
        rows = [
            dict(base, full="span", cut="other"),
            dict(base, full="other", cut="abstain"),
            dict(base, full="span", cut="guard"),
        ]
        result = pairs.summarize(rows)
        self.assertEqual(result["full_span_and_cut_explicit_stop"], 1)
        self.assertEqual(result["requests"], 21)
        self.assertEqual(result["full"], {"span": 2, "other": 1})
