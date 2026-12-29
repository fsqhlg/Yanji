import unittest
from pathlib import Path
from unittest import skipUnless

from scripts.bench import measures, summarize
from scripts.trials import CASES, score


class Evaluation(unittest.TestCase):
    def test_word_overlap_is_not_an_answer(self):
        case = next(c for c in CASES if c["name"] == "tool")
        for answer in (case["topic"], "工具调用如何验证参数", "工具调用如何验证参数 Schema？"):
            example = {
                "claims": [{"text": answer}],
                "end_reason": "模型归纳",
                "verification": {"intact": True},
            }
            self.assertFalse(score(example, case)["answer"])

    def test_hit_is_not_full_recall(self):
        r = measures([{"text": "a"}, {"text": "b"}], {"b", "c"})
        self.assertEqual(r["recall@3"], 0.5)
        self.assertEqual(r["hit@3"], 1)
        self.assertEqual(r["mrr@10"], 0.5)
        self.assertAlmostEqual(r["ndcg@10"], 0.38685, places=5)
        self.assertEqual(measures([], {"a"})["mrr@10"], 0)

    def test_paired_summary_includes_ties(self):
        good = measures([{"text": "a"}], {"a"})
        bad = measures([], {"a"})
        summary = summarize(
            [
                {"bm25": a, "hybrid": b, "pool": 2, "lex_ms": 0, "full_ms": 1}
                for a, b in [(good, bad), (bad, good), (good, good)]
            ]
        )
        self.assertEqual(summary["paired_mrr"]["ties"], 1)
        self.assertEqual(summary["paired_mrr"]["mean"], 0)

    def test_offline_replay_uses_identical_evidence(self):
        import json
        from unittest.mock import patch

        from scripts.replay import CHALLENGES, RECORDS, replay

        with patch("httpx.Client", side_effect=AssertionError("network in replay")):
            for case in CHALLENGES:
                packet = json.loads((RECORDS / (case["name"] + ".json")).read_text("utf-8"))
                result = replay(case, packet)
                self.assertTrue(result["passed"])
                self.assertEqual(bool(result["guards"]), case["name"] != "versions")
                self.assertTrue(result["same_evidence"])

    def test_replay_checks_fixture_and_trace_before_execution(self):
        import json

        from scripts.replay import CHALLENGES, RECORDS, replay

        case = CHALLENGES[0]
        packet = json.loads((RECORDS / "contact.json").read_text("utf-8"))
        with self.assertRaises(ValueError):
            replay({**case, "topic": "changed"}, packet)
        packet["report"] = "changed"
        with self.assertRaises(ValueError):
            replay(case, packet)

    def test_journal_stops_before_an_interrupted_write(self):
        import json

        from scripts.bench import read_journal, settings

        opts = settings(6129, False)
        header = (json.dumps(opts) + "\n").encode()
        row = {
            "i": 17,
            "pool": 3,
            "lex_ms": 0.9,
            "bm25": measures([{"text": "direct"}], {"direct"}),
        }
        line = (json.dumps(row) + "\n").encode()
        clean = header + line
        results, offset = read_journal(clean + b'{"i":18,"pool":', opts)
        self.assertEqual(results, [row])
        self.assertEqual(offset, len(clean))
        for raw in (
            clean + line,
            header + b"invalid\n",
            header + line.replace(b"0.9", b"NaN"),
            header + line.replace(b'"i": 17', b'"i": -1'),
        ):
            with self.subTest(raw=raw[-40:]), self.assertRaises(ValueError):
                read_journal(raw, opts)
        with self.assertRaisesRegex(ValueError, "Different benchmark"):
            read_journal(clean, settings(6129, True))

    @skipUnless(
        (Path(__file__).parents[1] / "reports/t2-public.jsonl.gz").is_file(),
        "Optional historical evaluation archive",
    )
    def test_published_ranking_scores_are_reproducible(self):
        from pathlib import Path

        from scripts.bench import verify_archive

        results = verify_archive(Path(__file__).parents[1] / "reports")
        self.assertEqual(results["queries"] + results["excluded"], 6129)
        self.assertEqual(
            sum(results["paired_mrr"][k] for k in ("wins", "ties", "losses")), results["queries"]
        )
        self.assertEqual(results["candidates"], 97422)
