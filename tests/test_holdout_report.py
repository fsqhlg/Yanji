import unittest

from scripts import holdout_report as report


class HoldoutReport(unittest.TestCase):
    def test_paired_totals_match_the_frozen_run(self):
        study = report.load()
        report.validate(study)
        cases = study["cases"]
        self.assertEqual(
            report.paired(cases),
            {(False, True): 12, (True, False): 1, (True, True): 7, (False, False): 4},
        )
        natural = [c for c in cases if c["style"] == "natural"]
        for version, expected in (
            ("baseline", (8, 1, 34, 48, 64678)),
            ("merged", (19, 13, 79, 60, 90934)),
        ):
            s = report.summarize(cases, version)
            self.assertEqual((s["total"], s["targets"]), (24, 89))
            self.assertEqual(
                (
                    s["correct"],
                    report.summarize(natural, version)["correct"],
                    s["cited"],
                    s["calls"],
                    s["tokens"],
                ),
                expected,
            )

    def test_rejects_bad_citations_and_missing_cases(self):
        for refs in ([1, 1], [0], [500], [True]):
            study = report.load()
            study["cases"][0]["merged"]["cited"] = refs
            with self.assertRaises(ValueError):
                report.validate(study)
        study = report.load()
        study["cases"].pop()
        with self.assertRaises(ValueError):
            report.validate(study)
