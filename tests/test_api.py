import importlib.util
import os
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from yanji.model import Model
from yanji.report import verify
from yanji.store import Store

with (
    tempfile.TemporaryDirectory() as _dir,
    patch.dict(os.environ, {"YANJI_DB": _dir + "/unused.db"}),
):
    from app import build


class API(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.db = Store(temp.name + "/api.db")
        self.client = self.enterContext(TestClient(build(self.db)))

    def create(self, payload=None, run=True):
        data = payload or {"topic": "长任务如何中断恢复"}
        result = self.client.post("/jobs?run=" + str(run).lower(), json=data)
        self.assertEqual(result.status_code, 201, result.text)
        return "/jobs/" + str(result.json()["id"])

    def test_events_resume_and_export(self):
        url = self.create()
        body = self.client.get(url + "/events")
        self.assertIn("text/event-stream", body.headers["content-type"])
        s = self.client.get(url).json()
        ids = [int(line[4:]) for line in body.text.splitlines() if line.startswith("id: ")]
        self.assertEqual(ids, list(range(1, s["version"] + 1)))
        self.assertEqual(s["status"], "done")
        self.assertTrue(s["verification"]["intact"])
        self.assertNotIn("text", s["candidates"][0])
        replay = self.client.get(url + "/events", headers={"Last-Event-ID": str(ids[-2])})
        self.assertTrue(replay.text.startswith(f"id: {ids[-1]}\n"))
        result = self.client.get(url + "/export/json")
        self.assertEqual(result.status_code, 200)
        self.assertTrue(verify(result.json())["intact"])
        self.assertIn("# 证据", self.client.get(url + "/export/md").text)

    def test_compare_reads_checked_versions_and_preserves_both_tasks(self):
        topic = "录音保留多久？"
        old, new = [
            self.create(
                {"topic": topic, "source": "notes", "notes": [{"title": "条款", "text": text}]}
            )
            for text in ("录音保留 14 天。", "录音保留 45 天。")
        ]
        for path in (old, new):
            self.client.get(path + "/events").raise_for_status()
        first, second = [self.client.get(p).json() for p in (old, new)]
        url = f"{new}/changes/{first['id']}"
        response = self.client.get(url, params={"version": second["version"]}).raise_for_status()
        changes = response.json()
        self.assertEqual(changes["common_evidence"], 0)
        self.assertIn("14 天", changes["before"]["claims"][0]["text"])
        self.assertIn("45 天", changes["after"]["claims"][0]["text"])
        self.assertEqual([first, second], [self.client.get(p).json() for p in (old, new)])
        self.assertEqual(self.client.get(url + "?version=1").status_code, 409)
        self.assertEqual(
            self.client.get(new + f"/changes/{second['id']}?version=1").status_code, 409
        )
        self.client.delete(old, params={"version": first["version"]}).raise_for_status()
        self.assertEqual(
            self.client.get(url, params={"version": second["version"]}).status_code, 404
        )

    def test_private_input_local_only(self):
        private = "实验数据记录：长任务在人工批准后恢复执行。"
        url = self.create(
            {
                "topic": "实验数据",
                "source": "notes",
                "notes": [{"title": "测试记录", "text": private}],
            }
        )
        self.client.get(url + "/events")
        result = self.client.get(url).json()
        self.assertIn(private, result["report"])
        self.assertNotIn("library", result)
        self.assertNotIn("notes", result)
        self.assertNotIn(private, self.client.get("/jobs").text)
        self.assertEqual(self.client.get(url + "/evidence/D2").status_code, 404)
        self.assertTrue(self.client.get(url + "/evidence/D1").json()["valid"])
        self.assertEqual(self.client.get("/memory").json(), [])
        saved = self.client.post(url + "/memory/D1", json={}).json()
        self.assertEqual(saved[0]["doc"]["text"], private)
        self.assertEqual(self.client.delete("/memory/" + str(saved[0]["id"])).json(), [])

    def test_only_a_terminal_task_at_the_confirmed_version_can_be_removed(self):
        url = self.create(run=False)
        self.assertEqual(self.client.delete(url).status_code, 422)
        self.assertEqual(self.client.delete(url + "?version=1").status_code, 409)
        self.client.post(url + "/control", json={"action": "run", "version": 1}).raise_for_status()
        self.client.get(url + "/events")
        version = self.client.get(url).json()["version"]
        self.client.post(url + "/memory/D1", json={}).raise_for_status()
        updated = self.client.post(
            url + "/review", json={"version": version, "index": 0, "verdict": "supported"}
        ).json()
        self.assertEqual(self.client.delete(url + f"?version={version}").status_code, 409)
        remove_url = url + "?version=" + str(updated["version"])
        self.assertEqual(
            self.client.delete(remove_url, headers={"Sec-Fetch-Site": "cross-site"}).status_code,
            403,
        )
        self.assertEqual(self.client.delete(remove_url).json()["removed_bookmarks"], 1)
        self.assertEqual(self.client.delete(remove_url).status_code, 404)
        for path in ("", "/events", "/evidence/D1", "/export/json"):
            self.assertEqual(self.client.get(url + path).status_code, 404)
        for path in ("/jobs", "/memory"):
            self.assertEqual(self.client.get(path).json(), [])

    def test_concurrent_review_cannot_split_an_export(self):
        from scripts.audit import inspect

        url = self.create()
        self.client.get(url + "/events")
        state = self.client.get(url).json()
        load = self.db._events

        def review_between_queries(db, job, after=0):
            self.db.review(job, state["version"], 0, "partial")
            return load(db, job, after)

        with patch.object(self.db, "_events", review_between_queries):
            before = self.client.get(url + "/export/json").json()
        after = self.client.get(url + "/export/json").json()
        self.assertEqual((before["reviews"], after["reviews"]), ({}, {"0": "partial"}))
        self.assertEqual(after["version"], before["version"] + 1)
        for packet in (before, after):
            self.assertEqual(inspect(packet), [])

    def test_step_and_idempotency(self):
        req = {"headers": {"Idempotency-Key": "same"}, "json": {"topic": "知识检索"}}
        url = "/jobs/" + str(self.client.post("/jobs", **req).json()["id"])
        self.client.post("/jobs", **req)
        self.assertEqual(len(self.client.get("/jobs").json()), 1)
        self.assertEqual(self.client.get(url + "/export/md").status_code, 409)
        self.assertEqual(
            self.client.post(url + "/control", json={"version": 1, "action": "step"}).status_code,
            200,
        )
        self.client.get(url + "/events")
        s = self.client.get(url).json()
        self.assertEqual(s["status"], "paused")
        self.assertEqual(s["step"], 1)
        self.assertEqual(
            self.client.post(url + "/control", json={"version": 1, "action": "run"}).status_code,
            409,
        )

    def test_single_document_cannot_pass_cross_check(self):
        text = ("向量检索需要观察召回率。" * 50) + "另一个段落提到向量检索的准确率。" * 16
        url = self.create(
            {
                "topic": "向量检索",
                "source": "notes",
                "skill": "compare",
                "notes": [{"title": "实验记录", "text": text}],
            }
        )
        self.client.get(url + "/events")
        s = self.client.get(url).json()
        self.assertGreaterEqual(len(s["evidence"]), 2)
        self.assertFalse(s["claims"])
        self.assertEqual(s["end_reason"], "证据不足")

    def test_reject_bad_requests(self):
        c = self.client
        self.assertEqual(c.get("/jobs/999").status_code, 404)
        self.assertEqual(c.get("/jobs/" + "9" * 24).status_code, 422)
        self.assertEqual(c.post("/jobs", content="not JSON").status_code, 415)
        self.assertEqual(
            c.post(
                "/jobs", json={"topic": "x"}, headers={"Origin": "https://cross.example"}
            ).status_code,
            403,
        )
        self.assertEqual(c.post("/jobs", json={"topic": "x", "model": True}).status_code, 503)
        for bad in [
            {"topic": " "},
            {"topic": "x", "tool": "shell"},
            {"topic": "x", "notes": [{"text": "a", "title": "n"}]},
            {"topic": "x", "source": "notes"},
            {"topic": "x", "model": 1},
            {"topic": "a" * 201},
        ]:
            self.assertEqual(c.post("/jobs", json=bad).status_code, 422)

    def test_optional_password(self):
        with (
            patch.dict(os.environ, {"YANJI_PASSWORD": "test"}),
            TestClient(build(self.db, workers=False)) as client,
        ):
            self.assertEqual(client.get("/jobs").status_code, 401)
            self.assertEqual(client.get("/jobs", auth=("yanji", "test")).status_code, 200)

    def test_client_must_confirm_the_exact_service_before_creating_a_model_job(self):
        local = Model("one", "http://127.0.0.1:8032/v1/chat/completions", True)
        remote = Model("one", "https://api.openai.com/v1/chat/completions", False)
        body = {
            "topic": "审核交付说明",
            "source": "notes",
            "model": True,
            "notes": [{"title": "内部", "text": "只交给本地模型的文本"}],
        }
        with TestClient(build(self.db, model=local, workers=False)) as before:
            displayed = before.get("/config").json()["model"]
        with TestClient(build(self.db, model=remote, workers=False)) as after:
            for extra in ({}, {"expected_model": displayed}, {"expected_model": "openai/two"}):
                rejected = after.post("/jobs?run=true", json={**body, **extra})
                self.assertEqual(rejected.status_code, 409)
                self.assertNotIn("只交给", rejected.text)
            self.assertEqual(after.get("/jobs").json(), [])
            self.assertEqual(
                after.post(
                    "/jobs", json={"topic": "离线", "expected_model": "openai/one"}
                ).status_code,
                409,
            )
            self.assertEqual(after.post("/jobs", json={"topic": "离线"}).status_code, 201)
        with TestClient(build(self.db, model=local, workers=False)) as ok:
            job = ok.post("/jobs", json={**body, "expected_model": displayed}).json()["id"]
            snapshot = ok.get(f"/jobs/{job}").json()
            self.assertEqual(snapshot["model_id"], displayed)
            self.assertNotIn("expected_model", snapshot)

    def test_request_retry_after_provider_switch_never_aliases_a_different_model(self):
        headers = {"Idempotency-Key": "same-id"}
        for local, status in [(True, 201), (True, 201), (False, 409)]:
            model = Model("one", "unused", local)
            with TestClient(build(self.db, model=model, workers=False)) as client:
                response = client.post(
                    "/jobs",
                    headers=headers,
                    json={"topic": "断点恢复", "model": True, "expected_model": model.identity},
                )
                self.assertEqual(response.status_code, status)
                self.assertEqual(len(client.get("/jobs").json()), 1)
        self.assertEqual(self.db.get(1)["model_id"], "local/one")

    @unittest.skipUnless(importlib.util.find_spec("mcp"), "optional MCP SDK")
    def test_real_stdio_roundtrip(self):
        from yanji.mcp_client import search

        docs = search("library", "工具调用")
        self.assertTrue(any("函数调用" in d["title"] for d in docs))

    def test_read_only_archive_is_independent_of_live_runs(self):
        from scripts.audit import inspect

        url = self.create({"topic": "个人任务只读检查"}, run=False)
        original = self.client.get(url).json()
        for key in ("restore", "dispute", "absent-before", "absent", "injection"):
            result = self.client.get("/examples/" + key)
            self.assertEqual(result.status_code, 200)
            self.assertFalse(inspect(result.json()))
            self.assertNotIn(original["topic"], result.text)
            self.assertIn("attachment", result.headers["content-disposition"])
        self.assertEqual(self.client.get("/examples/other").status_code, 404)
        self.assertEqual(self.client.post("/examples/restore", json={}).status_code, 405)
        self.assertEqual(self.client.get(url).json(), original)
        self.assertEqual(len(self.client.get("/jobs").json()), 1)
