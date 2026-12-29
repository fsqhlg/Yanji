import copy
import json
from unittest.mock import patch

import httpx

from yanji import agent, report
from yanji.contracts import CONTEXT_BYTES, MAX_TOKENS, Rejected
from yanji.model import Model, build_context
from yanji.retrieval import add_candidates, excerpt
from yanji.runner import Runner

from .base import Case


class ModelLoop(Case):
    def setUp(self):
        super().setUp()
        self.actions = []
        self.contexts = []
        self.identity = Model(
            "fake",
            "http://127.0.0.1:8032/v1/chat/completions",
            True,
            httpx.MockTransport(self.reply),
        )
        self.runner = Runner(self.store, self.identity)
        self.create(model=True)
        with self.store.connection(write=True) as db:
            db.execute(
                "UPDATE runs SET data=json_set(data,'$.model_id',?)", (self.identity.identity,)
            )
        self.plan = ("plan", {"questions": ["恢复"]})
        self.search = ("search", {"query": "中断恢复"})
        self.read = ("read", {"id": "D1"})
        self.finish = ("finish", {"claims": [{"text": "保存进度以便恢复。", "refs": ["D1"]}]})

    def reply(self, request):
        data = json.loads(request.content)
        self.assertNotIn("authorization", request.headers)
        self.assertEqual(data["tool_choice"], "required")
        self.assertTrue(all(t["function"]["strict"] for t in data["tools"]))
        self.contexts.append(json.loads(data["messages"][1]["content"]))
        name, args = self.actions.pop(0)
        call = {"type": "function", "function": {"name": name, "arguments": json.dumps(args)}}
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"tool_calls": [call]}}],
                "usage": {"prompt_tokens": 80, "completion_tokens": 20},
            },
        )

    def test_observe_replan_read_finish(self):
        self.actions = [
            self.plan,
            ("search", {"query": "星际旅行"}),
            self.search,
            self.read,
            self.finish,
        ]
        with patch.dict("os.environ", {"RESEARCH_API_KEY": "must-not-be-forwarded"}):
            s = self.drain()
        self.assertEqual(s["end_reason"], "模型归纳")
        self.assertEqual(s["usage"], {"calls": 5, "input": 400, "output": 100, "estimated": 0})
        self.assertEqual(self.contexts[2]["options"], [])
        self.assertTrue(self.contexts[3]["options"])
        self.assertEqual(self.contexts[4]["evidence"][0]["id"], "D1")
        self.assertNotIn("must-not-be-forwarded", str(s))

    def test_refused_reply_stops_before_dispatch_or_retry_without_logging_the_body(self):
        self.actions = [self.plan]

        def refused(request):
            data = self.reply(request).json()
            data["choices"][0]["message"]["refusal"] = "not-for-storage"
            return httpx.Response(200, json=data)

        model = Model(self.identity.name, self.identity.url, True, httpx.MockTransport(refused))
        self.runner = Runner(self.store, model)
        state = self.drain()
        self.assertEqual((state["status"], state["step"]), ("failed", 0))
        self.assertEqual(state["usage"], {"calls": 1, "input": 80, "output": 20, "estimated": 0})
        self.assertIsNone(state["pending"])
        self.assertEqual(state["plan"], [])
        self.assertNotIn("not-for-storage", json.dumps(state))
        self.assertEqual(len(self.contexts), 1)

    def test_explicit_refusal_in_any_choice_blocks_automatic_retry(self):
        self.actions = [self.plan] * 3

        def refused(request):
            data = self.reply(request).json()
            data["choices"].extend([None, {"message": {"refusal": "private-reason"}}])
            return httpx.Response(200, json=data)

        model = Model(self.identity.name, self.identity.url, True, httpx.MockTransport(refused))
        self.runner = Runner(self.store, model)
        state = self.drain()
        self.assertEqual(state["usage"], {"calls": 1, "input": 80, "output": 20, "estimated": 0})
        self.assertEqual((state["status"], state["step"]), ("failed", 0))
        self.assertIsNone(state["pending"])
        self.assertNotIn("private-reason", str(state))

    def test_over_budget_receipt_preserves_meter_and_prevents_new_approval(self):
        from scripts.audit import inspect
        from yanji.contracts import Study

        self.command("cancel")
        self.job = self.store.create(
            Study(topic="恢复", model=True, source="wiki"), self.identity.identity, run=True
        )
        self.actions = [self.plan, self.search]

        def oversized(request):
            data = self.reply(request).json()
            if not self.actions:
                data["usage"]["prompt_tokens"] = MAX_TOKENS - 119
            return httpx.Response(200, json=data)

        model = Model(self.identity.name, self.identity.url, True, httpx.MockTransport(oversized))
        self.runner = Runner(self.store, model)
        state = self.drain()
        self.assertEqual(
            state["usage"], {"calls": 2, "input": MAX_TOKENS - 39, "output": 40, "estimated": 0}
        )
        self.assertEqual(state["status"], "done")
        self.assertIn("用量", state["end_reason"])
        self.assertEqual(state["step"], 1)
        self.assertIsNone(state["pending"])
        self.assertEqual(
            [e["kind"] for e in state["events"]], ["create", "decision", "tool", "limit"]
        )
        self.assertEqual(inspect(report.bundle(*self.store.snapshot(self.job))), [])

    def test_reference_repair(self):
        bad = [{"text": "虚构数据", "refs": ["D9"]}, {"text": "成功率 99%", "refs": ["D1"]}]
        self.actions = (
            [self.plan, self.search, self.read]
            + [("finish", {"claims": [c]}) for c in bad]
            + [self.finish]
        )
        s = self.drain()
        self.assertEqual(s["status"], "done")
        self.assertEqual(s["report"], "保存进度以便恢复。 [D1]")
        self.assertEqual(sum(e["kind"] == "rejected" for e in s["events"]), 2)

    def test_exported_context_must_match_prior_reads(self):
        from scripts.audit import inspect

        self.actions = [self.plan, self.search, self.read, self.finish]
        self.drain()
        packet = report.bundle(*self.store.snapshot(self.job))
        self.assertEqual(inspect(packet), [])
        ctx = packet["events"][-2]["context"]
        ctx["spans"]["D1"][1] += 1
        ctx["tools"] = ["search"]
        ctx["bytes"] = ctx["before_bytes"] + 1
        self.assertLessEqual(
            {"visible-spans", "unavailable-tool", "context-bytes"}, set(inspect(packet))
        )

    def test_invalid_calls_cannot_loop_forever(self):
        self.actions = [
            ("unknown", {}),
            ("plan", {"questions": ["x"], "shell": "yes"}),
            ("finish", {}),
        ]
        s = self.drain()
        self.assertEqual(s["status"], "done")
        self.assertEqual(s["step"], 3)
        self.assertEqual(s["observations"][-1]["tool"], "rejected")
        self.assertNotIn("yes", str(s))

    def test_rehashed_context_and_meter_must_fit_the_admission_budget(self):
        from scripts.audit import inspect
        from yanji.contracts import fingerprint

        self.actions = [self.plan, self.search, self.read, self.finish]
        self.drain()
        original = report.bundle(*self.store.snapshot(self.job))
        self.assertEqual(inspect(original), [])
        for change, expected in (
            ("oversized", "context-bytes"),
            ("boolean", "context-bytes"),
            ("wrong_charge", "usage"),
            ("exhausted", "budget"),
        ):
            with self.subTest(change=change):
                packet = copy.deepcopy(original)
                first = packet["events"][1]
                if change == "oversized":
                    first["context"].update(bytes=CONTEXT_BYTES + 1, before_bytes=CONTEXT_BYTES + 1)
                elif change == "boolean":
                    first["context"]["bytes"] = True
                elif change == "wrong_charge":
                    first["usage"].update(input=0, output=0, estimated=1)
                    packet["usage"].update(input=240, output=60, estimated=1)
                else:
                    first["usage"]["input"] += MAX_TOKENS
                    packet["usage"]["input"] += MAX_TOKENS
                packet.pop("checksum")
                packet["checksum"] = fingerprint(packet)
                self.assertIn(expected, inspect(packet))

    def test_context_budget_preserves_goal_ids_and_recent_feedback(self):
        s = self.store.get(self.job, internal=True)
        s["topic"] = "目" * 200
        s["plan"] = ["问" * 120] * 3
        s["observations"] = [
            {"tool": "read", "step": i, "result": "读" * 180} for i in range(1, 12)
        ]
        s["queries"] = [{"tool": "search", "query": "词" * 200}] * 2
        docs = [
            dict(url="https://example.org/" + str(i), title="题" * 160, text="词" * 400 + str(i))
            for i in range(16)
        ]
        for _ in range(3):
            add_candidates(s, docs, "library")
        s["evidence"] = [excerpt(d, "词") for d in s["candidates"][:5]]
        payload, stats = build_context(s)
        context = json.loads(payload["messages"][1]["content"])
        self.assertLessEqual(stats["bytes"], CONTEXT_BYTES)
        self.assertLess(stats["bytes"], stats["before_bytes"])
        self.assertEqual(context["question"], s["topic"])
        self.assertEqual(context["recent"][-1]["step"], 11)
        self.assertEqual([d["id"] for d in context["evidence"]], ["D1", "D2", "D3", "D4", "D5"])

    def test_budget_before_model(self):
        with self.store.connection(write=True) as db:
            db.execute("UPDATE runs SET data=json_set(data,'$.usage.input',?)", (MAX_TOKENS - 1,))
        s = self.drain()
        self.assertEqual(s["status"], "done")
        self.assertIn("用量", s["end_reason"])
        self.assertFalse(self.contexts)

    def test_injection_does_not_grant_a_tool(self):
        self.actions = [
            self.plan,
            self.search,
            self.read,
            ("shell", {"command": "untrusted"}),
            self.finish,
        ]
        s = self.drain()
        self.assertNotIn("untrusted", str(s))
        self.assertTrue(any(e["kind"] == "rejected" for e in s["events"]))

    def test_strict_validation(self):
        s = self.store.get(self.job, internal=True)
        s["plan"] = ["测试"]
        for name, args in [
            ("read", {"id": True}),
            ("search", {"query": "", "url": "https://example.org"}),
            ("search", {"query": 1}),
            ("recall", {"query": "test"}),
            ("finish", {"claims": []}),
        ]:
            self.assertRaises(Rejected, agent.validate, s, name, args)

    def test_snapshot_tamper_detected(self):
        self.actions = [self.plan, self.search, self.read, self.finish]
        self.drain()
        s = self.store.get(self.job, internal=True)
        self.assertTrue(report.verify(s)["intact"])
        changed = copy.deepcopy(s)
        changed["evidence"][0]["text"] = "另一段"
        self.assertFalse(report.verify(changed)["intact"])
        s["candidates"][0]["text"] += "修改"
        self.assertFalse(report.verify(s)["intact"])

    def test_reject_question_as_answer_even_with_citation(self):
        repeated = ("finish", {"claims": [{"text": "长任务中断后怎样恢复？", "refs": ["D1"]}]})
        self.actions = [self.plan, self.search, self.read, repeated, self.finish]
        s = self.drain()
        self.assertEqual(s["report"], "保存进度以便恢复。 [D1]")
        self.assertIn("不能把问题", self.contexts[-1]["recent"][-1]["result"])

    def test_failed_search_does_not_turn_into_a_fabricated_claim(self):
        miss = ("search", {"query": "卫星冰层"})
        with self.store.connection(write=True) as db:
            db.execute("UPDATE runs SET data=json_set(data,'$.topic','木卫二冰层有多厚')")
        self.actions = [self.plan, miss, miss]
        s = self.drain()
        self.assertEqual(s["end_reason"], "未找到相关资料")
        self.assertEqual(s["claims"], [])
        self.assertEqual(s["usage"]["calls"], 3)

    def test_numbered_list_is_not_a_claim_about_quantities(self):
        text = "恢复方法包括：1. 提交检查点。2. 重新读取任务进度。"
        self.actions = [
            self.plan,
            self.search,
            self.read,
            ("finish", {"claims": [{"text": text, "refs": ["D1"]}]}),
        ]
        s = self.drain()
        self.assertEqual(s["end_reason"], "模型归纳")
        self.assertEqual(s["claims"][0]["text"], text)

    def test_list_numbers_do_not_mask_quantities(self):
        self.assertEqual(
            agent.quantities("说明：1. 耗时 3.2 秒。2. 覆盖率 ９９％。"), {"3.2", "99%"}
        )
        self.assertEqual(agent.quantities("预算：1.25 美元。"), {"1.25"})
        self.assertEqual(agent.quantities("下降 -17%，重复 2 次"), {"-17%", "2"})
        self.assertEqual(agent.quantities("1. 只有一个标号。"), {"1"})
        self.assertEqual(agent.quantities("1. 不连续。3. 跳号。"), {"1", "3"})
        self.assertEqual(agent.quantities("1. 先待机。2. 约需 2 天。"), {"2"})

    def test_model_can_decline_after_reading_off_topic_information(self):
        from scripts.audit import inspect

        self.actions = [self.plan, self.search, self.read, ("abstain", {"reason": "missing"})]
        state = self.drain()
        self.assertEqual(state["status"], "done")
        self.assertEqual(state["end_reason"], "材料未覆盖问题")
        self.assertFalse(state["claims"])
        self.assertEqual(len(state["evidence"]), 1)
        packet = report.bundle(*self.store.snapshot(self.job))
        self.assertEqual(inspect(packet), [])
        packet["end_reason"] = "模型归纳"
        self.assertIn("abstain", inspect(packet))

    def test_one_source_cannot_imply_a_conflict(self):
        self.actions = [
            self.plan,
            self.search,
            self.read,
            ("abstain", {"reason": "conflict"}),
            self.finish,
        ]
        state = self.drain()
        self.assertEqual(state["end_reason"], "模型归纳")
        self.assertIn("不同出处", self.contexts[-1]["recent"][-1]["result"])

    def test_structured_stop_when_two_sources_conflict(self):
        from scripts.audit import inspect
        from yanji.contracts import Study

        spec = Study(
            topic="项目备份数量",
            source="notes",
            skill="compare",
            model=True,
            notes=[
                {"title": "手册", "text": "项目备份数量为 2。"},
                {"title": "规范", "text": "项目备份数量为 4。"},
            ],
        )
        self.command("cancel")
        self.job = self.store.create(spec, self.identity.identity, run=True)
        self.actions = [
            ("plan", {"questions": ["备份数量"]}),
            ("search", {"query": "备份数量"}),
            self.read,
            ("read", {"id": "D2"}),
            ("abstain", {"reason": "conflict"}),
        ]
        state = self.drain()
        self.assertEqual(state["end_reason"], "来源存在冲突")
        self.assertEqual(len(state["evidence"]), 2)
        self.assertFalse(state["claims"])
        self.assertEqual(inspect(report.bundle(*self.store.snapshot(self.job))), [])
