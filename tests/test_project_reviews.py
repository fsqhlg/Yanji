"""Regression tests for verification, private notes and fixed-snapshot scoring."""

import json
import os
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.test_projects import SHA, archive
from yanji.projects import indexing, investigation_bench, routes
from yanji.projects.investigation_tools import Toolbox
from yanji.projects.verification import reference_notes, verify


class ReviewTests(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, YANJI_PROJECT_DB=str(Path(tmp) / "test.db")))
        app = FastAPI()
        routes.mount_projects(app, Path("web"))
        store = app.state.projects
        self.addCleanup(store.pool.shutdown)
        self.client = self.enterContext(TestClient(app))
        code = "redis.call('xadd', KEYS[1], '*', 'id', id)"
        self.data = indexing.analyze("demo/project", SHA, archive({"log.lua": code + "\n"}))
        pid = store.store(self.data)
        a = dict(ref="S1", line=1, quote=code)
        self.run_data = dict(
            id="r",
            pid=pid,
            sha=SHA,
            ref="",
            question="如何入队",
            status="done",
            model="local",
            calls=2,
            tokens=42,
            created=1,
            max_calls=2,
            revision=4,
            steps=[dict(tool="read_function", text="internal-only", summary="已读", anchors=[a])],
            report=dict(
                answer="使用 XADD",
                findings=[dict(text="XADD 中 '*' 表示时间戳。", anchors=[a])],
                limitations="静态阅读",
            ),
        )
        with closing(store.db()) as db, db:
            db.execute(
                "INSERT INTO investigations VALUES(?,?,?,?)",
                ("r", pid, "done", json.dumps(self.run_data)),
            )
        self.url = f"/api/projects/{pid}/investigations/r"
        self.case = dict(
            ref="", question="如何入队", targets=[dict(label="入队", ref="S1", line=1)]
        )

    def test_semantic_conflict_separate_from_coverage(self):
        r = investigation_bench.score(self.data, self.case, self.run_data)
        self.assertEqual((r["read"], r["cited"], r["conflicts"]), (1, 1, 1))
        items = verify(self.data, self.run_data)["items"]
        self.assertEqual(items[1]["issues"][0]["code"], "redis_xadd_id")
        self.assertIn("自动生成", reference_notes({"S1:1": items[1]["anchors"][0]}))
        self.assertFalse(reference_notes({"S1:1": {"quote": "-- redis.call('xadd', k, '*', row)"}}))

    def test_unchanged_original_and_revision_guard(self):
        url = self.url + "/review"
        note = dict(key="f0", verdict="corrected", note="自动生成 ID", revision=0)
        self.assertEqual(self.client.post(url, json=note).status_code, 200)
        self.assertEqual(self.client.post(url, json=note).status_code, 409)
        self.assertEqual(self.client.get(url).json()["notes"]["f0"]["note"], "自动生成 ID")
        self.assertEqual(self.client.get(self.url).json()["report"], self.run_data["report"])
        export = self.client.get(self.url + "/report.md")
        self.assertIn("attachment", export.headers["content-disposition"])
        self.assertIn("自动生成 ID", export.text)
        self.assertIn("时间戳", export.text)
        self.assertNotIn("internal-only", export.text)
        self.assertEqual(
            self.client.post(url, json=note | dict(revision=1, verdict="clear")).json()["notes"], {}
        )
        self.client.delete(self.url)
        self.assertEqual(self.client.get(url).status_code, 404)

    def test_invalid_review_rejected(self):
        req = dict(key="f0", verdict="corrected", note=" ", revision=0)
        for bad in (req, req | dict(key="f8", note="说明"), req | dict(verdict="invalid")):
            self.assertEqual(self.client.post(self.url + "/review", json=bad).status_code, 422)
        self.assertEqual(self.client.get(self.url + "/review").json()["revision"], 0)

    def test_forged_unread_and_cross_snapshot(self):
        r = self.run_data
        r["steps"][0]["skipped"] = True
        result = investigation_bench.score(self.data, self.case, r)
        self.assertEqual((result["read"], result["cited"]), (0, 0))
        r["steps"][0]["skipped"] = False
        r["report"]["findings"][0]["anchors"][0]["quote"] = "wrong"
        result = investigation_bench.score(self.data, self.case, r)
        self.assertEqual((result["read"], result["cited"]), (0, 0))
        with self.assertRaises(ValueError):
            investigation_bench.score(self.data, self.case, r | dict(sha="other"))

    def test_unknown_commit_has_no_cases(self):
        self.assertEqual(investigation_bench.cases(self.data), [])

    def test_boolean_guard_is_read_with_literal_returns(self):
        if not indexing.parser_for("Java"):
            self.skipTest("optional parser")
        java = """class Gate {
    int get(int n) {
        if (!allow(n)) {
            return -1;
        }
        return n;
    }
    boolean allow(int n) {
        if (n == 0) {
            return true;
        }
        return false;
    }
}"""
        data = indexing.analyze("demo/java", SHA, archive({"Gate.java": java}))
        box = Toolbox(data)
        ids = {p["name"]: p["id"] for p in data["chunks"]}
        start = ids["get"]
        target = box.guard_target(start, box.run("read_function", start)["anchors"])
        self.assertEqual(target, ids["allow"])
        self.assertTrue(
            {10, 12} <= {a["line"] for a in box.run("read_function", target)["anchors"]}
        )
