import unittest

from scripts import holdout_report as holdout
from scripts import stability_report as report


class StabilityReport(unittest.TestCase):
    def test_counts_all_attempts_and_only_three_of_three_as_stable(self):
        versions = report.join_runs(holdout.load(), report.load())
        stats = [report.summarize(cases) for cases in versions]
        self.assertEqual([s["stable"] for s in stats], [18, 21, 21])
        self.assertEqual(sum(s["calls"] for s in stats), 546)
        self.assertEqual(sum(s["tokens"] for s in stats), 923650)
        self.assertEqual(
            stats[-1],
            {
                "rounds": [23, 23, 22],
                "correct": 68,
                "attempts": 72,
                "stable": 21,
                "unstable": ["H02", "H14", "H22"],
                "cited": 264,
                "targets": 267,
                "calls": 181,
                "tokens": 307013,
            },
        )
        missed = [c for c in versions[-1] if c["merged"]["grade"] != "A"]
        self.assertEqual(report.summarize(missed)["stable"], 5)

    def test_rejects_changed_protocol_missing_round_or_bad_reference(self):
        study = holdout.load()
        data = report.load()
        data["protocol_sha256"] = "0" * 64
        with self.assertRaises(ValueError):
            report.join_runs(study, data)
        data = report.load()
        data["versions"][1]["cases"]["H01"].pop()
        with self.assertRaises(ValueError):
            report.join_runs(study, data)
        data = report.load()
        data["versions"][2]["cases"]["H01"][1]["cited"] = [0]
        with self.assertRaises(ValueError):
            report.join_runs(study, data)
