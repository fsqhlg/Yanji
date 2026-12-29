"""The evaluation process may die independently of a job or its model server."""

import json
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest import skipUnless
from unittest.mock import patch

from scripts import trials
from yanji.model import Model


class ResumableTrials(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.out = Path(root.name)
        self.cases = trials.CASES[:2]
        self.model = Model("qwen3-1.7b", "http://127.0.0.1:8032/v1/chat/completions", True)
        self.enterContext(redirect_stdout(StringIO()))

    def archived(self, case, model, hybrid):
        root = Path(__file__).parents[1] / "reports/qwen-round4"
        packet = json.loads((root / (case["name"] + ".json")).read_text("utf-8"))
        return trials.result_for(case, packet), packet

    def evaluate(self, *, resume=True, hybrid=True):
        return trials.run_suite(self.cases, self.model, hybrid, self.out, resume)

    @skipUnless(
        (Path(__file__).parents[1] / "reports/qwen-round4/restore.json").is_file(),
        "Optional historical evaluation archive",
    )
    def test_resume_uses_existing_failure_and_finishes_only_missing_case(self):
        with (
            patch(
                "scripts.trials.run",
                side_effect=[self.archived(self.cases[0], self.model, True), KeyboardInterrupt()],
            ),
            self.assertRaises(KeyboardInterrupt),
        ):
            self.evaluate()
        self.assertFalse((self.out / "summary.json").exists())
        first = (self.out / "restore.json").read_bytes()
        with patch("scripts.trials.run", side_effect=self.archived) as calls:
            summary = self.evaluate()
            calls.assert_called_once_with(self.cases[1], self.model, True)
            self.assertEqual((summary["passed"], summary["count"]), (1, 2))
            self.assertFalse(summary["results"][0]["passed"])
            self.assertEqual(first, (self.out / "restore.json").read_bytes())
        with patch("scripts.trials.run", side_effect=AssertionError("repeated inference")):
            self.assertEqual(self.evaluate(), summary)

    @skipUnless(
        (Path(__file__).parents[1] / "reports/qwen-round4/restore.json").is_file(),
        "Optional historical evaluation archive",
    )
    def test_incompatible_run_and_corrupted_case_are_rejected(self):
        with patch("scripts.trials.run", side_effect=self.archived):
            self.evaluate()
        with patch("scripts.trials.run", side_effect=AssertionError("repeated inference")):
            with self.assertRaisesRegex(ValueError, "Output exists"):
                self.evaluate(resume=False)
            with self.assertRaisesRegex(ValueError, "configuration changed"):
                self.evaluate(hybrid=False)
            file = self.out / "restore.json"
            doc = json.loads(file.read_text("utf-8"))
            doc["events"].pop()
            trials.atomic_json(file, doc)
            with self.assertRaisesRegex(ValueError, "inconsistent"):
                self.evaluate()

    def test_disk_error_keeps_last_good_file(self):
        path = self.out / "result.json"
        trials.atomic_json(path, {"n": 1})
        with (
            patch("scripts.trials.os.replace", side_effect=OSError("disk failure")),
            self.assertRaises(OSError),
        ):
            trials.atomic_json(path, {"n": 2})
        self.assertEqual(json.loads(path.read_bytes()), {"n": 1})
        self.assertEqual(list(self.out.iterdir()), [path])

    @skipUnless(
        (Path(__file__).parents[1] / "reports/qwen-round5/manifest.json").is_file(),
        "Optional historical evaluation archive",
    )
    def test_published_run_recomputes_from_evidence_without_inference(self):
        root = Path(__file__).parents[1] / "reports/qwen-round5"
        cases = trials.CASES + trials.CHALLENGES
        summary = json.loads((root / "summary.json").read_text("utf-8"))
        config = json.loads((root / "manifest.json").read_text("utf-8"))
        # The historical implementation is pinned in the archive. Later changes to
        # the runtime must not require another model call to audit the old result.
        self.assertEqual(config["cases"], {c["name"]: trials.fingerprint(c) for c in cases})
        rows = []
        for c in cases:
            packet = json.loads((root / (c["name"] + ".json")).read_text("utf-8"))
            self.assertEqual(packet["model"], config["model"])
            self.assertEqual(packet["hybrid"], config["hybrid"])
            rows.append(trials.result_for(c, packet))
        self.assertEqual(
            summary,
            {
                "model": config["model"],
                "hybrid": config["hybrid"],
                "count": len(rows),
                "passed": sum(row["passed"] for row in rows),
                "results": rows,
            },
        )
        self.assertEqual(sum(row["usage"]["calls"] for row in rows), 45)
        self.assertEqual(
            [row["case"] for row in rows if row["guards"]], ["contact", "absent", "dispute"]
        )
