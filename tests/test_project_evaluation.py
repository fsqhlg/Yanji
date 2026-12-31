"""Offline tests for evaluation accounting, isolation and version matching."""

import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from scripts import evaluate_projects as evaluation


def snapshot():
    return dict(
        repo="example/test",
        sha="a" * 40,
        files=[
            dict(path="src/Api.java", lines=["class Api {}", "void apply() {}"]),
            dict(path="jobs/Worker.java", lines=["void apply() {}"]),
            dict(path="scripts/write.lua", lines=["return 1"]),
        ],
        chunks=[
            dict(id="S1", file=0, start=1, end=1, name="Api", fn=False),
            dict(id="S2", file=0, start=2, end=2, name="apply", fn=True),
            dict(id="S3", file=1, start=1, end=1, name="apply", fn=True),
            dict(id="S4", file=2, start=1, end=1, name="write", fn=False),
        ],
        map={"summary": "PRIVATE_MARKER"},
        entries=[{"claim": "PRIVATE_MARKER"}],
    )


def questions():
    return [
        dict(
            id="entry",
            question="如何调用脚本？",
            targets=[
                dict(file="src/Api.java", symbol="apply"),
                dict(file="write.lua", symbol=None),
            ],
        ),
        dict(
            id="job",
            question="后台任务在哪里处理？",
            targets=[dict(file="Worker.java", symbol="apply")],
        ),
    ]


class ProjectEvaluation(unittest.TestCase):
    def test_cutoff_target_coverage_and_mrr(self):
        def enhanced(src, query, limit):
            self.assertNotIn("map", src.data)
            self.assertNotIn("entries", src.data)
            self.assertEqual(limit, 2)
            return ["S4", "S2"] if query == "如何调用脚本？" else ["S3"]

        with (
            patch.object(evaluation.Sources, "search", return_value=["S1", "S2", "S3"]),
            patch.object(evaluation, "retrieve", enhanced),
        ):
            report = evaluation.evaluate(snapshot(), questions(), k=2)
        self.assertNotIn("PRIVATE_MARKER", json.dumps(report))
        first, second = report["results"]
        self.assertEqual(first["baseline"]["ranks"], [2, None])
        self.assertEqual(first["enhanced"]["ranks"], [2, 1])
        self.assertIsNone(second["baseline"]["first_rank"])
        self.assertEqual(report["baseline"]["hits"], 1)
        self.assertEqual(report["baseline"]["hit_rate"], 0.5)
        self.assertEqual(report["baseline"]["mrr"], 0.25)
        self.assertEqual(report["baseline"]["complete"], 0)
        self.assertAlmostEqual(report["baseline"]["recall"], 1 / 3)
        self.assertEqual(report["enhanced"]["matched"], 3)
        self.assertEqual(report["enhanced"]["complete"], 2)
        self.assertEqual(report["enhanced"]["recall"], 1)
        self.assertEqual(report["enhanced"]["mrr"], 1)

    def test_baseline_only_and_unresolvable_targets(self):
        with patch.object(evaluation, "retrieve", None):
            data = snapshot()
            report = evaluation.evaluate(data, questions())
            self.assertIsNone(report["enhanced"])
            self.assertIsNone(report["results"][0]["enhanced"])
            for invalid in (0, -1, True):
                with self.assertRaises(ValueError):
                    evaluation.evaluate(data, questions(), k=invalid)
            with self.assertRaises(ValueError):
                evaluation.evaluate(data)
            data["files"].append(dict(path="other/Worker.java", lines=[]))
            with self.assertRaisesRegex(ValueError, "不唯一"):
                evaluation.evaluate(data, questions())

    def test_reject_duplicate_or_missing_targets_and_fabricated_refs(self):
        cases = questions()[:1]
        with patch.object(evaluation, "retrieve", return_value=["S404"]):
            with self.assertRaisesRegex(ValueError, "片段"):
                evaluation.evaluate(snapshot(), cases)
        cases[0]["targets"].append(dict(file="Api.java"))
        with self.assertRaisesRegex(ValueError, "重叠"):
            evaluation.evaluate(snapshot(), cases)
        cases[0]["targets"] = [dict(file="Api.java", symbol="missing")]
        with self.assertRaisesRegex(ValueError, "不存在"):
            evaluation.evaluate(snapshot(), cases)

    def test_db_is_read_only_and_project_parameterized(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "snapshot #1.db"
            with self.assertRaises(sqlite3.OperationalError):
                evaluation.load_snapshot(path, "abc")
            self.assertFalse(path.exists())
            with closing(sqlite3.connect(path)) as db, db:
                db.execute("CREATE TABLE projects (id TEXT, data TEXT)")
                db.execute("INSERT INTO projects VALUES (?,?)", ("abc", json.dumps(snapshot())))
            before = path.read_bytes()
            self.assertEqual(evaluation.load_snapshot(path, "abc"), snapshot())
            with self.assertRaises(ValueError):
                evaluation.load_snapshot(path, "abc' OR 1=1 --")
            self.assertEqual(before, path.read_bytes())
