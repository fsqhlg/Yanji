import json
import unittest
from unittest.mock import patch

from scripts import cross_probe as probe
from scripts import cross_project as cp
from yanji.projects import engine, investigation
from yanji.projects.investigation_bench import DOCS


class CrossProject(unittest.TestCase):
    def test_review_never_transfers_to_new_answer(self):
        import hashlib

        from scripts.cross_report import grade

        d = dict(id="t", mode="rag", status="done", answer="old")
        labels = {
            "t": {"labels": {"rag": {"mark": "A", "sha256": hashlib.sha256(b"old").hexdigest()}}}
        }
        self.assertEqual(grade(labels, d), "A")
        self.assertEqual(grade({}, d), "U")
        with self.assertRaises(ValueError):
            grade(labels, dict(d, answer="other"))

    def test_line_weight_and_all_targets(self):
        targets = [dict(ref=k) for k in ["S1", "S1", "S2"]]
        score = cp.measure(["S3", "S1"], targets)
        self.assertEqual(score, dict(ranks=[2, 2, None], matched=2, complete=False, rr=0.5))
        miss = cp.measure([], targets)
        metrics = cp.summarize([{"x": score}, {"x": miss}], "x")
        self.assertAlmostEqual(metrics["recall"], 1 / 3)
        self.assertEqual(metrics["mrr"], 0.25)

    def test_pinned_splits_and_no_seed(self):
        seen = set()
        for name in cp.SUITES:
            d = json.loads((DOCS / f"investigation-cases.{name}.json").read_text(encoding="utf8"))
            self.assertRegex(d["sha"], r"^[0-9a-f]{40}$")
            self.assertEqual(sum(c["probe"] for c in d["cases"]), 5)
            self.assertEqual(sum(c["split"] == "test" for c in d["cases"]), 20)
            for c in d["cases"]:
                self.assertNotIn(c["id"], seen)
                seen.add(c["id"])
                self.assertFalse(c["ref"])
                self.assertTrue(c["rubric"])
                if c["probe"]:
                    self.assertEqual(c["split"], "test")
                self.assertEqual(
                    len(c["targets"]), len({(t["path"], t["line"]) for t in c["targets"]})
                )
        self.assertEqual(len(seen), 100)

    def test_limited_actions_filtered_in_prompt_and_schema(self):
        choices = ["analyze_branches:S1", "trace_calls:S2", "read_function:S3", "finish"]
        req = investigation.Request(
            "、".join(choices), engine.obj(tool=engine.options(*choices)), 240
        )
        with patch.object(probe, "original_plan", return_value=req):
            r = probe.limited_plan({})
        self.assertEqual(r.schema["properties"]["tool"]["enum"], choices[2:])
        self.assertEqual(r.prompt, "、".join(choices[2:]))

    def test_control_preview_rejects_secrets(self):
        with patch.dict("os.environ", DEEPSEEK_API_KEY="dummy-offline-test"):
            p = {
                "model": probe.MODEL,
                "messages": [
                    {"role": "system", "content": "ok"},
                    {"role": "user", "content": "dummy-offline-test"},
                ],
            }
            with self.assertRaises(ValueError):
                probe.check(p)
            p["messages"][1]["content"] = "public material"
            probe.check(p)

    def test_offline_rankers_cannot_see_labels(self):
        from tests.test_project_evaluation import snapshot

        q = dict(
            question="query",
            id="1",
            targets=[dict(ref="S1")],
            split="test",
            probe=True,
            rubric="not part of the search",
        )
        with (
            patch.object(cp.Sources, "search", return_value=[]) as a,
            patch.object(cp, "retrieve", return_value=[]) as b,
        ):
            cp.evaluate(snapshot(), [q])
            a.assert_called_once_with(["query"], limit=8)
            self.assertEqual(b.call_args.args[1], "query")
