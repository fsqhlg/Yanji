"""Offline regressions for pinned source references and saved project sessions."""

import io
import os
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from unittest.mock import Mock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from yanji.projects import engine, indexing, routes

SHA = "a" * 40
FIXTURE = {
    "src/Counter.java": """class Counter {
    @Override
    public int nextValue() {
        return count++;
    }
}
""",
    "src/run.lua": "redis.call('xadd', queue, '*', 'id', id)\n",
    "job.py": "def ack():\n    stream.acknowledge('g', key)\n",
}


def archive(files=None, sha=SHA):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.comment = sha.encode()
        for name, content in (files or FIXTURE).items():
            z.writestr("demo-" + SHA + "/" + name, content)
    return buf.getvalue()


def snapshot():
    return indexing.analyze("demo/repo", SHA, archive())


class Sources(unittest.TestCase):
    def test_flow_orders_caller_before_indirect_callee(self):
        if not indexing.parser_for("Python"):
            self.skipTest("optional Python grammar not installed")
        raw = archive(
            {
                "flow.py": "def consume():\n    handle()\ndef handle():\n    persist()\ndef persist():\n    return True\n"
            }
        )
        src = indexing.Sources(indexing.analyze("team/test", SHA, raw))
        entry, middle, write = src.parts
        steps = [{"ref": write}, {"ref": entry}]
        self.assertEqual(engine.order_by_calls(src, steps, [entry, write]), steps)
        self.assertEqual(engine.order_by_calls(src, steps, [entry, middle, write]), steps[::-1])

    def test_only_public_repository_home(self):
        self.assertEqual(indexing.repo_name("https://github.com/team/foo.git/"), "team/foo")
        for text in (
            "https://example.com/a/b",
            "http://127.0.0.1/r/x",
            "a/../b",
            "a/..",
            "a/b?auth=x",
            "https://github.com/team/repo/tree/main",
            "a/b#x",
        ):
            with self.subTest(text=text), self.assertRaises(ValueError):
                indexing.repo_name(text)

    def test_filter_and_redact_in_memory(self):
        files = {
            "../escape.java": "bad",
            "node_modules/p.js": "bad",
            ".env": "bad",
            "dump.sql": "bad",
            "out/a.java": "bad",
            "secrets.yaml": "bad",
            "lib.min.js": "bad",
            "app.js": 'const api_key = "test_value";\nfunction start() { return 1; }',
        }
        data = indexing.analyze("a/b", SHA, archive(files))
        self.assertEqual([f["path"] for f in data["files"]], ["app.js"])
        self.assertNotIn("test_value", str(data))
        self.assertEqual(data["lines"], 2)
        self.assertRaises(ValueError, indexing.analyze, "a/b", SHA, archive(sha="b" * 40))
        self.assertRaises(ValueError, indexing.analyze, "a/b", SHA, b"not a zip")

    def test_java_and_pinned_reference(self):
        if not indexing.parser_for("Java"):
            self.skipTest("optional Java grammar not installed")
        src = indexing.Sources(snapshot())
        key = src.search(["nextValue"])[0]
        self.assertIn("@Override", src.body(key))
        self.assertIn("L2-5", src.label(key))
        url = indexing.source_url("a/b", SHA, "src/A #.java", 2, 5)
        self.assertTrue(url.endswith(SHA + "/src/A%20%23.java#L2-L5"))

    def test_read_and_api_expansion(self):
        src = indexing.Sources(snapshot())
        keys = engine.related_apis(src, "确认消息时 XACK 和写入 Stream 在哪里？")
        self.assertEqual({src.filename(k) for k in keys}, {"job.py", "run.lua"})
        read, body = src.context(keys + ["S9999"] + keys)
        self.assertEqual(read, keys)
        self.assertIn("acknowledge", body)
        self.assertEqual(engine.citations(["S9999", keys[0], keys[0]], read), [keys[0]])

    def test_planned_read_and_measurement_guard(self):
        m = Mock()
        m.generate.side_effect = [
            {"refs": ["S1", "S9999"], "terms": ["ack"]},
            {"action": "finish", "refs": [], "terms": []},
            {"refs": ["S1", "S9999"], "status": "源码支持", "finding": "ok", "suggestion": "ok"},
        ]
        result = engine.audit(snapshot(), "压测达到 1000 QPS", m, lambda line: None)
        self.assertEqual(result["status"], "待实测")
        self.assertEqual(result["refs"], ["S1"])
        self.assertEqual(m.generate.call_count, 3)

    def test_method_reference_must_come_from_read_context(self):
        with patch.object(engine, "explore", return_value=(["S1"], "context", [])):
            m = Mock()
            m.generate.return_value = {"points": [{"ref": "S234", "text": "nextValue"}]}
            with self.assertRaises(engine.ModelError):
                engine.answer(snapshot(), "function?", m, lambda msg: None)

    def test_interview_feedback_uses_real_quote_and_stops(self):
        data = snapshot()
        data["map"] = {"steps": [{"ref": "S1"}]}
        m = Mock()
        m.generate.return_value = dict(
            evidence="invented",
            feedback="ok",
            missing="",
            verdict="回答完整",
            reference="reference",
            refs=["S1"],
            follow="next",
        )
        turns = [
            dict(question="q1", answer="x"),
            dict(question="q2", answer="y"),
            dict(question="q3"),
        ]
        out = engine.interview(data, "S1", turns, "我不会", m, lambda msg: None)
        self.assertEqual(len(out["turns"]), 3)
        self.assertEqual(out["turns"][-1]["evidence"], "")
        self.assertNotEqual(out["turns"][-1]["verdict"], "回答完整")


class ProjectApi(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.enterContext(
            patch.dict(
                os.environ,
                {"YANJI_PROJECT_DB": temp.name + "/test.db", "YANJI_CODE_MODEL": "offline"},
            )
        )
        app = FastAPI()
        routes.mount_projects(app, Path("web"))
        self.store = app.state.projects
        self.addCleanup(self.store.pool.shutdown)
        self.client = self.enterContext(TestClient(app))

    def task(self, action, **opts):
        url = "/api/projects/tasks"
        ack = self.client.post(url, json={"action": action, **opts})
        self.assertEqual(ack.status_code, 202, ack.text)
        for _ in range(200):
            state = self.client.get(url + "/" + ack.json()["id"]).json()
            if state["status"] != "busy":
                return state
            time.sleep(0.01)
        self.fail("task did not finish")

    def test_import_source_replay_and_remove(self):
        self.assertEqual(
            self.client.post(
                "/api/projects/tasks", json={"action": "import", "text": "a/.."}
            ).status_code,
            422,
        )
        with (
            patch.object(routes, "download", return_value=("a/b", SHA, archive())),
            patch.object(engine, "overview", return_value={"steps": [{"ref": "S1"}]}),
        ):
            created = self.task("import", text="a/b")
        self.assertEqual(created["status"], "done")
        pid = created["project"]
        url = "/api/projects/" + pid
        self.assertNotIn("lines", self.client.get(url).json()["files"][0])
        source = self.client.get(url + "/source/S1").json()
        self.assertIn(SHA, source["url"])
        self.assertIn("lines", source)
        with patch.object(
            engine, "interview", return_value={"turns": [{"question": "why"}], "node": "S1"}
        ):
            eid = self.task("start", project=pid, ref="S1")["entry"]
        stale = self.task("reply", project=pid, parent=eid, turn=2, text="late")
        self.assertEqual(stale["status"], "error")
        self.assertEqual(self.client.get(url).json()["entries"][0]["id"], eid)
        self.client.delete(url + "/entries/" + eid)
        self.assertRaises(ValueError, self.store.store, {}, pid, "interview", eid)
        self.client.delete(url)
        self.assertEqual(self.client.get("/api/projects").json()["projects"], [])
        self.assertEqual(self.store.entries(pid), [])
