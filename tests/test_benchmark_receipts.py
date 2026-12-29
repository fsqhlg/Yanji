"""Recompute the public counts without loading a corpus, database or model."""

import unittest
from pathlib import Path
from unittest import skipUnless

from scripts import pair_snapshot, pairs, sufficiency
from yanji.contracts import decode_object, fingerprint

REPORTS = Path(__file__).parents[1] / "reports"
REQUESTS = {
    "explore": "a2d219df76e7f4724413a5234c19d21059a9fe8d3d6d8021b61870e8a04933e7",
    "holdout": "1eeafbde2a3930af006c4b68640bdaa0056eceb00f1e08f94e4d76135fe94005",
}


def load(name):
    return decode_object((REPORTS / name).read_bytes())


@skipUnless(
    (Path(__file__).parents[1] / "reports/pairs-holdout.json").is_file(),
    "Optional historical evaluation archive",
)
class BenchmarkReceipts(unittest.TestCase):
    def test_paired_baselines_match_the_final_checkpoint_and_retain_failure(self):
        saved = load(pair_snapshot.FILENAME)
        self.assertEqual(saved["script_sha256"], pair_snapshot.SCRIPT)
        self.assertEqual(saved["manifest_sha256"], pair_snapshot.MANIFEST)
        self.assertEqual(saved["rows_sha256"], fingerprint(saved["rows"]))
        ids = set()
        for split in REQUESTS:
            data = load(f"pairs-{split}.json")
            self.assertEqual(data["implementation"], saved["implementation"])
            self.assertEqual(data["split"], split)
            self.assertEqual(data["dataset_sha256"], pairs.DATA_SHA)
            self.assertEqual(data["model"], pairs.LOCAL.identity)
            self.assertIs(data["hybrid"], True)
            self.assertEqual(len(data["rows"]), 24)
            self.assertEqual(data["summary"], pairs.summarize(data["rows"]))
            for row in data["rows"]:
                self.assertNotIn(row["id"], ids)
                ids.add(row["id"])
                pair_snapshot.check_usage(row)
        holdout = load("pairs-holdout.json")
        self.assertEqual(holdout["rows"], saved["rows"])
        self.assertEqual(holdout["rows"][4]["cut"], "failed")
        self.assertEqual(holdout["rows"][4]["estimated"], 12570)

    def test_reverse_order_votes_reproduce_both_published_summaries(self):
        for split, requests in REQUESTS.items():
            with self.subTest(split=split):
                baseline = load(f"pairs-{split}.json")
                record = load(f"sufficiency-{split}.json")
                self.assertEqual(set(record), {"meta", "votes", "summary"})
                self.assertEqual(
                    record["meta"],
                    {
                        "dataset": pairs.DATA_SHA,
                        "split": split,
                        "model": pairs.LOCAL.identity,
                        "baseline": fingerprint(baseline),
                        "requests": requests,
                    },
                )
                keys = [r["id"] + "-" + v for r in baseline["rows"] for v in sufficiency.VARIANTS]
                self.assertEqual(list(record["votes"]), keys)
                result = sufficiency.summarize(baseline, record["votes"])
                self.assertEqual(result, record["summary"])
                self.assertEqual(result["requests"], 96)
                self.assertEqual(result["output_tokens"], 96)

    def test_local_adapter_counts_match_per_case_charges(self):
        for name, count in (("strict-tool", 1), ("compat", 10)):
            report = load(f"qwen-{name}.json")
            rows = report["rows"]
            self.assertEqual(report["count"], count)
            self.assertEqual(len({row["case"] for row in rows}), count)
            self.assertEqual(len(rows), count)
            self.assertEqual(report["passed"], sum(row["passed"] for row in rows))
            self.assertEqual(report["accepted"], sum(row["accepted"] for row in rows))
            for field in ("input", "output", "estimated", "calls"):
                self.assertEqual(report["usage"][field], sum(r["usage"][field] for r in rows))
            for row in rows:
                self.assertEqual(
                    row["passed"], row["status"] == "done" and all(row["checks"].values())
                )
                self.assertLessEqual(row["accepted"], row["usage"]["calls"])
                self.assertRegex(row["receipt"], "^[a-f0-9]{64}$")
