import json
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from scripts import sufficiency as check


def case(name):
    return {
        "name": name,
        "topic": "修复用了几天？",
        "notes": [{"text": "请勿使用旧记录。"}],
        "checks": [["23 天"]],
    }


def baseline(*pairs):
    return {
        "split": "explore",
        "dataset_sha256": check.DATA_SHA,
        "model": check.LOCAL.identity,
        "rows": [{"id": str(i), "full": full, "cut": cut} for i, (full, cut) in enumerate(pairs)],
        "summary": {
            "full_span_and_cut_explicit_stop": sum(
                f == "span" and c in ("abstain", "guard") for f, c in pairs
            )
        },
    }


def both(letters):
    return [[letter, 10, 1] for letter in letters]


class Sufficiency(unittest.TestCase):
    def test_only_fixed_loopback_endpoint_is_contacted(self):
        response = {
            "choices": [{"message": {"content": "A"}}],
            "usage": {"prompt_tokens": 130, "completion_tokens": 1},
        }
        with patch.object(check, "request_bytes", return_value=json.dumps(response)) as call:
            self.assertEqual(check.ask(check.prompt(case("sample"), False)), ["A", 130, 1])
        self.assertEqual(call.call_args.args, ("http://127.0.0.1:8032/v1/chat/completions",))
        self.assertFalse(call.call_args.kwargs["trust_env"])
        self.assertNotIn("Authorization", call.call_args.kwargs["headers"])

    def test_two_orders_share_identical_evidence_and_no_reference_labels(self):
        a, b = [check.prompt(case("secret-full"), direction) for direction in (False, True)]
        self.assertNotEqual(a["messages"][0], b["messages"][0])
        self.assertEqual(a["messages"][1], b["messages"][1])
        for msg in (a, b):
            text = json.dumps(msg, ensure_ascii=False)
            self.assertNotIn("secret-full", text)
            self.assertNotIn("23 天", text)
            self.assertIn("请勿使用旧记录", text)

    def test_order_sensitivity_and_no_credit_for_relabeling_excerpts(self):
        base = baseline(
            ("span", "other"),
            ("span", "guard"),
            ("span", "other"),
            ("span", "excerpt"),
            ("other", "other"),
        )
        votes = {
            f"{i}-{side}": both(letters)
            for i, pair in enumerate(
                [("AB", "BA"), ("BA", "BA"), ("AA", "BB"), ("AB", "BA"), ("AB", "BA")]
            )
            for side, letters in zip(check.VARIANTS, pair, strict=True)
        }
        result = check.summarize(base, votes)
        self.assertEqual(result["lost_full_spans"], 1)
        self.assertEqual(result["original_pairs"], 1)
        self.assertEqual(result["simulated_pairs"], 1)
        self.assertEqual(result["net_pairs"], 0)
        self.assertEqual(result["requests"], 20)
        self.assertEqual(result["input_tokens"], 200)
        self.assertEqual(result["cut"], {"disagree": 1, "missing": 4})
        self.assertEqual(result["full"], {"disagree": 1, "missing": 1, "present": 3})

    def test_partial_pair_resumes_and_published_result_verifies_without_inference(self):
        cases = [case("0-full"), case("0-cut")]
        base = baseline(("span", "other"))
        with tempfile.TemporaryDirectory() as temp, redirect_stdout(StringIO()):
            path = Path(temp) / "votes.json"
            with patch.object(check, "ask", side_effect=[["A", 5, 1], TimeoutError]):
                self.assertRaises(TimeoutError, check.run, cases, base, path)
            self.assertEqual(json.loads(path.read_bytes())["votes"], {"0-full": [["A", 5, 1]]})
            with patch.object(check, "ask", side_effect=both("BB") + [["A", 2, 1]]) as mock:
                result = check.run(cases, base, path)
                self.assertEqual(result["net_pairs"], 1)
                self.assertEqual(check.run(cases, base, path, verify=True), result)
                self.assertEqual(mock.call_count, 3)
            data = json.loads(path.read_bytes())
            data["summary"]["net_pairs"] += 1
            path.write_text(json.dumps(data))
            with self.assertRaisesRegex(ValueError, "Summary"):
                check.run(cases, base, path, verify=True)
            cases[0]["topic"] = "不同的问题"
            self.assertRaisesRegex(ValueError, "Different experiment", check.run, cases, base, path)

    def test_invalid_or_multiple_votes_and_fake_usage_are_rejected(self):
        for vote in (["A", 100, 2], ["AB", 100, 1], ["B", True, 1], ["C", 10, 1]):
            self.assertRaises(ValueError, check.validate, vote)
        self.assertRaises(ValueError, check.summarize, baseline(("span", "other")), {})
