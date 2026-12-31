"""Tests for source-location search, trace routes and bounded, offline path simulation."""

import io
import os
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from yanji.projects import branches, explorer, indexing, routes
from yanji.projects.retrieval import ranked, retrieve


def sample(statements=None):
    code = (
        statements
        or """
        if (item == null) {
            reject();
            return;
        }
        boolean sent = send(item);
        if (sent) { ack(); return; }
        if (n >= maximum) {
            reject();
            ack();
        }"""
    )
    raw = io.BytesIO()
    with zipfile.ZipFile(raw, "w") as archive:
        archive.writestr(
            "demo/src/Handler.java",
            """class Handler {
    void receive(Object item,int n) {
        """
            + code
            + """
    }
    void ack() {
        queue.acknowledge(group, key);
    }
    void reject() { queue.add(key); }
    boolean send(Object item) { return publish(item); }
}
""",
        )
        archive.writestr(
            "demo/service.py", "def choose_worker(index):\n    return workers[index]\n"
        )
    data = indexing.analyze("sample/demo", "0" * 40, raw.getvalue())
    ref = next((part["id"] for part in data["chunks"] if part["name"] == "receive"), "S1")
    data["map"] = {"steps": [{"ref": ref}]}
    return data, ref


@unittest.skipUnless(indexing.parser_for("Java"), "requires the optional Java parser")
class Paths(unittest.TestCase):
    def test_qualified_claim_links_each_distinct_call_site(self):
        data, ref = sample()
        entries = [
            {"kind": "audit", "claim": "只有投递成功才确认消息", "refs": [ref]},
            {"kind": "audit", "claim": "转发器确认消息", "refs": [ref]},
            {"kind": "audit", "claim": "只有投递成功才确认消息", "refs": []},
        ]
        branches.attach_checks(data, entries)
        self.assertNotIn("witness", entries[1])
        self.assertNotIn("witness", entries[2])
        proof = entries[0]["witness"]
        self.assertEqual(len(proof["sites"]), 2)
        self.assertEqual(proof["total"], 4)
        self.assertEqual([v["index"] for v in proof["instances"]], [1, 2])
        self.assertEqual([v["guard"]["text"] for v in proof["instances"]], ["sent", "n >= maximum"])

    def test_condition_call_is_not_quizzed_as_absent(self):
        data, ref = sample("if (send(item)) { return; }\n send(item);")
        cases = explorer.inspect_trace(data, ref)["branches"]["paths"]
        self.assertTrue(cases)
        self.assertFalse(
            any("target" in c for case in cases for step in case["steps"] for c in step["calls"])
        )

    def test_early_return_and_failure(self):
        data, ref = sample()
        trace = explorer.inspect_trace(data, ref)
        paths = trace["branches"]["paths"]
        self.assertEqual(
            [[c["value"] for c in p["checks"]] for p in paths],
            [[True], [False, True], [False, False, True], [False, False, False]],
        )
        calls = [
            [call["name"] for step in p["steps"] for call in step["calls"] if call.get("target")]
            for p in paths
        ]
        self.assertEqual(calls, [["reject"], ["send", "ack"], ["send", "reject", "ack"], ["send"]])
        self.assertEqual(paths[0]["steps"][-1]["kind"], "return")
        self.assertEqual(trace["choices"][0]["count"], 4)
        src = indexing.Sources(data)
        self.assertEqual(
            [key for key in retrieve(src, "XACK 确认消息") if src.parts[key]["name"] == "ack"],
            [next(k for k, c in src.parts.items() if c["name"] == "ack")],
        )

    def test_nested_else_and_throw(self):
        data, ref = sample(
            "if (bad) { throw new IllegalStateException(); } else if (expired) reject(); else ack();"
        )
        cases = explorer.inspect_trace(data, ref)["branches"]["paths"]
        self.assertEqual(len(cases), 3)
        self.assertEqual(cases[0]["steps"][-1]["kind"], "throw")
        self.assertEqual(cases[1]["steps"][0]["text"], "reject();")
        self.assertEqual(cases[2]["steps"][0]["text"], "ack();")

    def test_unsupported_and_excessive_paths_are_never_scored(self):
        for code in (
            "if (a) {while (b) ack();}",
            "if (a) {try { ack(); } catch (Exception e) {}}",
            "if (x) { Runnable job = () -> ack(); }",
            "if(flag) ack();\n" * 6,
            "if(x) { boolean v = x && send(item); }",
        ):
            with self.subTest(code=code):
                data, ref = sample(code)
                result = explorer.inspect_trace(data, ref)["branches"]
                self.assertEqual(result["paths"], [])
                self.assertTrue(result["reason"])

    def test_offline_search_never_reads_study_history(self):
        data, ref = sample()
        data["entries"] = [{"claim": "history_only_marker"}]
        src = indexing.Sources(data)
        self.assertEqual(ranked(src, "historyonlymarker"), [])
        self.assertEqual(retrieve(src, "receive", 1), [ref])
        res = explorer.locate(data, "XACK")
        self.assertTrue(res["hits"])
        for hit in res["hits"]:
            part = src.parts[hit["ref"]]
            self.assertTrue(part["start"] <= hit["line"] <= part["end"])
            self.assertIn(hit["snippet"], data["files"][part["file"]]["lines"][hit["line"] - 1])


class InspectionAPI(unittest.TestCase):
    def test_inference_free_routes_and_bounds(self):
        data, ref = sample()
        with (
            tempfile.TemporaryDirectory() as root,
            patch.dict(
                os.environ, {"YANJI_CODE_MODEL": "", "YANJI_PROJECT_DB": root + "/snapshot.db"}
            ),
            patch(
                "yanji.projects.engine.Reader.generate",
                side_effect=AssertionError("unexpected model call"),
            ),
        ):
            app = FastAPI()
            routes.mount_projects(app, Path("web"))
            pid = app.state.projects.store(data)
            with TestClient(app) as client:
                base = f"/api/projects/{pid}"
                result = client.get(f"{base}/trace/{ref}").raise_for_status().json()
                self.assertEqual(result["ref"], ref)
                self.assertIn("branches", result)
                self.assertEqual(client.get(f"{base}/trace/{ref}?depth=9").status_code, 422)
                self.assertEqual(client.post(base + "/locate", json={"text": " "}).status_code, 422)
                self.assertEqual(
                    client.post(base + "/locate", json={"text": "a" * 501}).status_code, 422
                )
                self.assertTrue(client.post(base + "/locate", json={"text": "ack"}).json()["hits"])
                self.assertEqual(client.get(base + "/assessment").json()["results"], [])
                self.assertEqual(app.state.projects.entries(pid), [])
            app.state.projects.pool.shutdown()
