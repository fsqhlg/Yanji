"""Exercise the durable investigator via its HTTP boundary, without model services."""

import json
import os
import tempfile
import threading
import time
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.test_project_deepseek import KEY, MODEL, completion, mock_provider
from tests.test_projects import SHA, archive
from yanji.projects import deepseek, engine, indexing, investigation, routes
from yanji.projects import investigation_routes as api

JAVA = """class Relay {
    void relay(boolean done, boolean ready) {
        if (done) {
            ack();
            return;
        }
        if (ready) {
            ack();
        }
    }
    void ack() { mark(); }
}
"""


def choice(tool="find_references", arg="ack"):
    return dict(tool=tool, arg=arg, purpose="检查确认条件")


def report(key):
    return dict(
        answer="存在多处调用。",
        findings=[dict(text="这里会调用", citations=[key])],
        limitations="仅静态分析",
    )


class InvestigationAPI(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        self.db = Path(temp) / "projects.sqlite"
        self.enterContext(
            patch.dict(
                os.environ,
                YANJI_PROJECT_DB=str(self.db),
                YANJI_CODE_MODEL="offline",
                DEEPSEEK_API_KEY="",
            )
        )
        app = FastAPI()
        routes.mount_projects(app, Path("web"))
        self.client = self.enterContext(TestClient(app))
        self.store = app.state.projects
        self.addCleanup(self.store.pool.shutdown)
        data = indexing.analyze("demo/app", SHA, archive({"Relay.java": JAVA}))
        data["focus"] = "private-focus"
        self.ref = next(
            (c["id"] for c in data["chunks"] if c["name"] == "relay"), data["chunks"][0]["id"]
        )
        self.pid = self.store.store(data)
        self.store.store({"claim": "private-history"}, self.pid, "audit")
        self.url = f"/api/projects/{self.pid}/investigations"
        self.cloud = []
        self.responses = []
        self.enterContext(mock_provider(self._transport))

    def _transport(self, req):
        self.assertEqual(str(req.url), deepseek.ENDPOINT)
        self.cloud.append(json.loads(req.content))
        self.assertEqual(req.headers["authorization"], "Bearer " + KEY)
        raw = self.responses.pop(0)
        return raw if isinstance(raw, httpx.Response) else completion(json.dumps(raw))

    def start(self, **kw):
        content = dict(question="只有 ready 才会 ack 吗？", ref=self.ref, max_calls=2)
        r = self.client.post(self.url, json=content | kw)
        self.assertEqual(r.status_code, 201, r.text)
        self.detail = self.url + "/" + r.json()["id"]
        return r.json()

    def get(self):
        r = self.client.get(self.detail)
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def wait(self, status="done"):
        until = time.monotonic() + 5
        while time.monotonic() < until:
            result = self.get()
            if result["status"] not in api.ACTIVE:
                self.assertEqual(result["status"], status, result["message"])
                return result
            time.sleep(0.01)
        self.fail("worker did not settle")

    def control(self, state, action, expected=200):
        r = self.client.post(
            self.detail + "/control", json=dict(action=action, revision=state["revision"])
        )
        self.assertEqual(r.status_code, expected, r.text)
        return r.json()

    def test_branch_rows_and_fixed_citations(self):
        if not indexing.parser_for("Java"):
            self.skipTest("Java parser optional")
        answer = dict(
            answer="有其他路径",
            limitations="不证明执行成功",
        )
        with patch.object(
            engine.Reader,
            "generate",
            side_effect=[choice("analyze_branches:" + self.ref, ""), answer],
        ) as m:
            self.start()
            record = self.wait()
        self.assertEqual(m.call_count, 2)
        self.assertEqual(record["report"]["source"], "branches")
        self.assertEqual([r["sites"] for r in record["check"]["rows"]], [[4], [8], []])
        self.assertEqual(
            [[a["line"] for a in f["anchors"]] for f in record["report"]["findings"]],
            [[3, 4], [3, 7, 8], [3, 7]],
        )
        self.assertEqual(record["steps"][1]["tool"], "analyze_branches")
        self.assertEqual(self.cloud, [])

    def test_search_also_reads_mutation_and_stream_command_without_a_pin(self):
        raw = archive(
            {
                "job.lua": "local n = redis.call('get', KEYS[1])\n"
                "redis.call('incrby', KEYS[1], -1)\nredis.call('xadd', KEYS[3], '*', 'id', id)\n"
            }
        )
        data = indexing.analyze("demo/stream", SHA, raw)
        steps = investigation.initial_steps(data, "XADD", "")
        self.assertEqual([s["tool"] for s in steps], ["search_code", "read_function"])
        self.assertEqual(steps[1]["arg"], steps[0]["refs"][0])
        self.assertTrue({2, 3} <= {a["line"] for a in steps[1]["anchors"]})

    def test_action_before_ack_is_in_lexical_order(self):
        check = dict(
            ref="S1",
            name="ack",
            rows=[
                dict(
                    conditions=[dict(text="attempts >= limit", line=1, value=True)],
                    calls=[dict(line=2, name="save"), dict(line=3, name="ack")],
                    sites=[3],
                )
            ],
        )
        anchors = [
            dict(ref="S1", line=i, quote=text)
            for i, text in enumerate(["if (attempts >= limit) {", "save();", "ack();"], 1)
        ]
        req = investigation._path_report("问题", [dict(anchors=anchors)], check)
        run = {}
        investigation.apply_result(
            run, None, req, dict(answer="记录后确认", limitations="静态分析")
        )
        findings = run["report"]["findings"]
        self.assertEqual(
            [a["quote"] for a in findings[0]["anchors"]], [a["quote"] for a in anchors]
        )

    def test_unseen_citation_is_blocked_and_attempts_bounded(self):
        with patch.object(engine.Reader, "generate", side_effect=[choice(), report("S9999:1")]):
            self.start()
            r = self.wait("failed")
        self.assertIsNone(r["report"])
        self.assertFalse(r["can_resume"])
        self.assertEqual(r["calls"], 2)
        self.control(r, "resume", 409)

    def test_repeated_action_skips_tool_and_concludes_early(self):
        with patch.object(
            engine.Reader, "generate", side_effect=[choice(), choice(), report(f"{self.ref}:4")]
        ):
            self.start(max_calls=7)
            r = self.wait()
        self.assertEqual(r["calls"], 3)
        self.assertTrue(r["steps"][-1]["skipped"])

    def test_ignores_unseen_ids_and_rejects_unknown_tools(self):
        for action in ("read_function:S9999", "write_file", "trace_calls:xadd"):
            with (
                self.subTest(action=action),
                patch.object(engine.Reader, "generate", return_value=choice(action, "command")),
            ):
                self.start(max_calls=4)
                r = self.wait("failed")
            self.assertEqual(len(r["steps"]), 1)
            self.assertTrue(r["can_resume"])
            self.assertIsNone(r["report"])

    def test_action_menu_restricts_ids_and_language(self):
        raw = archive({"job.lua": "redis.call('xadd', key, '*', 'id', id)\n"})
        data = indexing.analyze("demo/stream", SHA, raw)
        steps = investigation.initial_steps(data, "XADD", "")
        req = investigation.plan(
            dict(question="XADD", max_calls=4, calls=0, steps=steps, conclude=False)
        )
        choices = req.schema["properties"]["tool"]["enum"]
        ref = steps[1]["arg"]
        self.assertIn("trace_calls:" + ref, choices)
        self.assertNotIn("read_function:" + ref, choices)
        self.assertFalse(any(t.startswith("analyze_branches") for t in choices))

    def test_pause_checkpoints_before_resuming(self):
        started, release = threading.Event(), threading.Event()

        def respond(*args):
            started.set()
            release.wait(4)
            return choice()

        with patch.object(engine.Reader, "generate", side_effect=respond):
            self.start()
            try:
                self.assertTrue(started.wait(3))
                self.assertEqual(self.client.delete(self.detail).status_code, 409)
                self.assertEqual(self.control(self.get(), "pause")["status"], "pausing")
            finally:
                release.set()
            r = self.wait("paused")
        self.assertEqual((r["calls"], len(r["steps"])), (1, 2))
        with patch.object(engine.Reader, "generate", return_value=report(f"{self.ref}:4")) as m:
            self.control(r, "resume")
            self.assertEqual(self.wait()["calls"], 2)
            self.assertEqual(m.call_count, 1)
        self.assertEqual(self.client.delete(self.detail).status_code, 200)
        self.assertEqual(self.client.get(self.detail).status_code, 404)

    def test_gate_note_requires_adjacent_literal_and_direct_guard(self):
        caller = [dict(quote="if (!gate.accepts(id)) {")]
        body = [dict(line=1, quote="if (!ready) {"), dict(line=2, quote="return true;")]
        note = investigation._gate_note(caller, body, "accepts")
        self.assertIn("条件为 false", note)
        self.assertIn("跳过", note)
        self.assertFalse(investigation._gate_note(caller, body, "unknown"))
        body[1]["line"] += 1
        self.assertFalse(investigation._gate_note(caller, body, "accepts"))

    def test_paired_writes_require_same_old_and_distinct_new_values(self):
        from types import SimpleNamespace

        def chain(old, new):
            return f'update()\n.eq("stage", {old})\n.set("stage", {new})\n.update();'

        bodies = {"S1": chain(1, 2), "S2": chain(3, 4), "S3": chain(1, 2), "S4": chain(1, 3)}
        src = SimpleNamespace(parts={k: dict(fn=True, file=0) for k in bodies}, body=bodies.get)
        box = SimpleNamespace(src=src, data={"files": [dict(lang="Java")]})
        self.assertFalse(investigation._paired_writes(box, list(bodies)[:3]))
        first, last = investigation._paired_writes(box, list(bodies))
        self.assertIn(first, ("S1", "S3"))
        self.assertEqual(last, "S4")

    def test_refusal_with_well_formed_action_never_enters_fallback(self):
        os.environ["DEEPSEEK_API_KEY"] = KEY
        payload = completion(json.dumps(choice())).json()
        payload["choices"][0]["message"]["refusal"] = "hidden refusal"
        self.responses = [httpx.Response(200, json=payload)]
        started = self.start(model=MODEL)
        self.control(started, "confirm")
        state = self.wait("failed")
        self.assertEqual(state["steps"], started["steps"])
        self.assertNotIn("hidden refusal", json.dumps(state))
        self.assertFalse(state.get("recoveries"))
        self.assertEqual((len(self.cloud), state["calls"], state["tokens"]), (1, 1, 27))
        self.assertGreater(state["prompt_bytes"], 0)
        self.assertEqual(state["reserved_output"], self.cloud[0]["max_tokens"])
        self.assertIsNone(state["preview"])
        self.control(state, "resume")
        self.assertIsNotNone(self.wait("preview")["preview"])
        self.assertEqual(len(self.cloud), 1)

    def test_cloud_invalid_action_uses_local_read_without_extra_charge(self):
        os.environ["DEEPSEEK_API_KEY"] = KEY
        self.responses = [choice("unknown")]
        self.control(self.start(model=MODEL), "confirm")
        state = self.wait("preview")
        self.assertEqual(len(self.cloud), 1)
        self.assertEqual(state["steps"][-1]["tool"], "analyze_branches")
        self.assertEqual(state["recoveries"][0]["call"], 1)
        self.assertEqual(state["tokens"], 27)

    def test_cloud_retry_requires_new_preview_and_rejects_unknown_line(self):
        os.environ["DEEPSEEK_API_KEY"] = KEY
        self.responses = [choice(), choice(), report("S99999:999"), report(f"{self.ref}:4")]
        state = self.start(model=MODEL, max_calls=4)
        for i in range(3):
            self.control(state, "confirm")
            state = self.wait("preview")
            self.assertEqual(len(self.cloud), i + 1)
        self.assertIsNone(state["report"])
        self.assertIn("上次输出", state["preview"]["messages"][1]["content"])
        self.control(state, "confirm")
        done = self.wait()
        self.assertEqual((done["calls"], done["tokens"]), (4, 108))
        self.assertEqual(self.cloud[-1], state["preview"])

    def test_cloud_rejects_multiple_commands_and_deduplicates_valid_refs(self):
        schema = engine.obj(question=engine.STR)
        raw = json.dumps({"question": "ok"})
        self.assertEqual(deepseek._decode("```json" + raw + "```", schema)["question"], "ok")
        for bad in (raw + raw, raw + "说明", raw[:-1]):
            with self.assertRaises(deepseek.InvalidOutput):
                deepseek._decode(bad, schema)
        refs = [f"S1:{i}" for i in range(6)]
        shape = engine.obj(
            findings=engine.arr(engine.obj(citations=engine.arr(engine.options(*refs), 1, 5)), 1, 5)
        )

        def parse(values):
            return deepseek._decode(json.dumps(dict(findings=[dict(citations=values)])), shape)

        self.assertEqual(parse(refs[:1] * 7)["findings"][0]["citations"], refs[:1])
        with self.assertRaises(deepseek.InvalidOutput):
            parse(refs)

    def test_adaptive_direct_preview_and_retry_preserve_scope(self):
        os.environ["DEEPSEEK_API_KEY"] = KEY
        self.responses = [
            dict(report("E1"), answer="会。实际上不会触发。", support="grounded"),
            dict(report("E1"), support="grounded"),
        ]
        state = self.start(
            question="relay 在 ready 时做什么？",
            ref="",
            strategy="adaptive",
            model=MODEL,
            max_calls=4,
        )
        self.assertEqual(state["route"], "direct")
        self.assertNotIn("private-focus", str(state["preview"]))
        self.control(state, "confirm")
        retry = self.wait("preview")
        self.assertEqual(len(self.cloud), 1)
        self.assertEqual(retry["calls"], 1)
        self.assertIsNone(retry["report"])
        self.control(retry, "confirm")
        done = self.wait()
        self.assertEqual(done["calls"], 2)
        self.assertEqual(self.cloud, [state["preview"], retry["preview"]])
        self.assertEqual(
            done["report"]["findings"][0]["anchors"][0], state["steps"][1]["anchors"][0]
        )

    def test_chinese_three_previews_scoped_and_abstains(self):
        os.environ["DEEPSEEK_API_KEY"] = KEY
        self.responses = [
            dict(symbols=["relay"], terms=["ack", "ready"]),
            dict(refs=[self.ref]),
            dict(report("E1"), answer="错误推测", support="insufficient"),
        ]
        first = self.start(
            question="投递前需要准备好吗？", ref="", strategy="adaptive", model=MODEL, max_calls=4
        )
        self.assertEqual(first["phase"], "rewrite")
        self.assertFalse(self.cloud)
        self.control(first, "confirm")
        second = self.wait("preview")
        self.assertEqual(second["phase"], "select")
        self.control(second, "confirm")
        third = self.wait("preview")
        self.assertNotIn("phase", third)
        self.assertIn("ack()", str(third["preview"]))
        self.control(third, "confirm")
        done = self.wait()
        self.assertEqual(done["report"]["support"], "insufficient")
        self.assertNotIn("错误推测", str(done))
        self.assertEqual(self.cloud, [x["preview"] for x in (first, second, third)])
        self.assertNotIn("private-", str(self.cloud))

    def test_cloud_two_approvals_exact_bodies_no_secrets(self):
        self.responses = [choice(), report(f"{self.ref}:4")]
        first = self.start(model=MODEL)
        self.assertFalse(first["cloud_ready"])
        self.assertEqual(first["status"], "preview")
        self.control(first, "confirm", 409)
        self.assertFalse(self.cloud)
        os.environ["DEEPSEEK_API_KEY"] = KEY
        self.control(first, "confirm")
        second = self.wait("preview")
        self.control(first, "confirm", 409)
        self.assertEqual(self.cloud, [first["preview"]])
        self.assertEqual(second["calls"], 1)
        self.control(second, "confirm")
        final = self.wait()
        self.assertEqual(self.cloud, [first["preview"], second["preview"]])
        self.assertEqual(final["tokens"], 54)
        self.assertEqual(final["prompt_bytes"], sum(deepseek.prompt_size(p) for p in self.cloud))
        self.assertNotIn("private-", json.dumps(self.cloud))
        self.assertNotIn(KEY.encode(), self.db.read_bytes())
        self.assertIsNone(final["preview"])
        self.assertEqual(self.client.delete(self.url.rsplit("/", 1)[0]).status_code, 200)
        self.assertEqual(self.client.get(self.detail).status_code, 404)

    def test_changed_payload_must_be_previewed_again(self):
        os.environ["DEEPSEEK_API_KEY"] = KEY
        first = self.start(model=MODEL)
        with patch.object(deepseek, "SYSTEM", "changed"):
            self.control(first, "confirm")
            r = self.wait("failed")
            self.assertEqual(r["calls"], 0)
            updated = self.control(r, "resume")
            self.assertNotEqual(first["preview"], updated["preview"])
            self.assertEqual(updated["status"], "preview")
        self.assertEqual(self.cloud, [])

    def test_local_alias_is_pinned_across_restart_and_restored_before_resume(self):
        with patch.object(self.store.pool, "submit"):
            run = self.start()
        self.assertEqual(run["local_model"], "offline")
        with patch.dict(os.environ, YANJI_CODE_MODEL="other"):
            after = api.Investigations(self.store).get(self.pid, run["id"])
            self.assertFalse(after["can_resume"])
            self.assertIn("别名", after["resume_issue"])
            self.control(after, "resume", 409)
            self.assertEqual(self.get(), after)
        with patch.object(
            engine.Reader, "generate", side_effect=[choice(), report(f"{self.ref}:4")]
        ):
            self.assertTrue(self.get()["can_resume"])
            self.control(after, "resume")
            self.assertEqual(self.wait()["calls"], 2)
        self.assertIn("offline", self.client.get(self.detail + "/report.md").text)

    def test_alias_changes_before_dispatch_or_between_steps_do_not_reserve(self):
        with patch.object(self.store.pool, "submit"):
            run = self.start()
        original = engine.Reader
        state = api.Investigations(self.store).get(self.pid, run["id"])
        self.assertEqual(state["status"], "paused")
        reader = original()
        reader.name = "changed-at-dispatch"
        with (
            patch.object(engine, "Reader", return_value=reader),
            patch.object(reader, "generate") as generate,
        ):
            self.control(state, "resume")
            failed = self.wait("failed")
            generate.assert_not_called()
        self.assertEqual(
            (failed["calls"], failed["prompt_bytes"], failed["reserved_output"]), (0, 0, 0)
        )

        def rotate(*args):
            os.environ["YANJI_CODE_MODEL"] = "other"
            return choice()

        with patch.object(original, "generate", side_effect=rotate) as dispatch:
            self.control(failed, "resume")
            state = self.wait("failed")
            self.assertEqual(dispatch.call_count, 1)
        self.assertEqual((state["calls"], len(state["steps"])), (1, 2))
        self.assertFalse(state["can_resume"])
        self.assertIn("别名", state["message"])

    def test_legacy_run_never_relabels_old_calls(self):
        with patch.object(engine.Reader, "generate", side_effect=engine.ModelError("offline")):
            self.start(max_calls=3)
            old = self.wait("failed")
        with closing(self.store.db()) as db, db:
            raw = api._load(db, self.pid, old["id"])
            raw.pop("local_model")
            api._save(db, raw, "paused")
        state = self.get()
        self.assertNotIn("local_model", state)
        with (
            patch.dict(os.environ, YANJI_CODE_MODEL="/fixture/private/model.gguf"),
            patch.object(
                engine.Reader, "generate", side_effect=[choice(), report(f"{self.ref}:4")]
            ),
        ):
            self.control(state, "resume")
            final = self.wait()
        self.assertEqual(final["local_model_from"], 2)
        md = self.client.get(self.detail + "/report.md").text
        self.assertIn("早期别名未知", md)
        self.assertNotIn("/fixture/private", md)

    def test_restart_before_and_after_reservation(self):
        os.environ["DEEPSEEK_API_KEY"] = KEY
        for reserved in (False, True):
            with self.subTest(reserved=reserved), patch.object(self.store.pool, "submit"):
                first = self.start(model=MODEL)
                rid = first["id"]
                approved = self.control(first, "confirm")
                if reserved:
                    with closing(self.store.db()) as db, db:
                        api.Investigations(self.store)._reserve(db, api._load(db, self.pid, rid))
                after = api.Investigations(self.store).get(self.pid, rid)
                self.assertEqual(after["status"], "paused")
                self.assertIsNone(after["preview"])
                self.assertEqual(after["calls"], int(reserved))
                self.assertEqual(after["prompt_bytes"] > 0, reserved)
                self.assertEqual(after["reserved_output"] > 0, reserved)
                self.control(approved, "confirm", 409)
                self.assertEqual(self.control(after, "resume")["status"], "preview")
        self.assertEqual(self.cloud, [])

    def test_queue_failure_and_output_reservation(self):
        with patch.object(self.store.pool, "submit", side_effect=RuntimeError("closed")):
            r = self.start(max_calls=7)
        self.assertEqual(r["status"], "failed")
        self.assertTrue(r["can_resume"])
        self.assertEqual(r["calls"], 0)
        with closing(self.store.db()) as db:
            raw = api._load(db, self.pid, r["id"])
        raw["prompt_bytes"] = 65000
        self.assertIsNotNone(api._prepare(raw)[0].evidence)
        raw["reserved_output"] = investigation.MAX_OUTPUT_TOKENS - 1
        self.assertFalse(api._resume(raw))

    def test_no_evidence_is_terminal(self):
        with patch.object(
            engine.Reader, "generate", return_value=choice("find_references", "notInRepo")
        ):
            self.start(ref="", question="zzzzzzzzzzzz")
            r = self.wait("failed")
        self.assertFalse(r["can_resume"])
        self.assertIsNone(r["report"])

    def test_input_and_snapshot_boundaries(self):
        for bad in (
            {"model": "arbitrary-provider"},
            {"max_calls": 8},
            {"ref": "S9999"},
            {"max_calls": True},
            {"key": "ignore-me"},
        ):
            r = self.client.post(self.url, json={"question": "分析调用"} | bad)
            self.assertEqual(r.status_code, 422)
        self.start(model=MODEL)
        self.assertEqual(self.client.get(self.detail.replace(self.pid, "wrong")).status_code, 404)
        self.assertEqual(self.client.get(self.url).json()["runs"][0]["model"], MODEL)
        self.assertEqual(self.cloud, [])
