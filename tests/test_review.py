import argparse
import copy
import json
from contextlib import redirect_stderr
from io import StringIO
from pathlib import Path
from unittest import skipUnless
from unittest.mock import patch

from scripts.audit import checked_file, inspect
from yanji import agent, report
from yanji.contracts import Study, fingerprint
from yanji.runner import Runner
from yanji.store import Conflict

from .base import Case


class Review(Case):
    def packet(self):
        s = self.store.get(self.job, internal=True)
        return report.bundle(s, self.store.events(self.job, 0))

    def test_review_is_versioned_and_does_not_change_text(self):
        self.create()
        s = self.drain()
        self.store.review(self.job, s["version"], 0, "partial")
        with self.assertRaises(Conflict):
            self.store.review(self.job, s["version"], 0, "supported")
        current = self.packet()
        self.assertEqual(current["report"], s["report"])
        self.assertEqual(current["reviews"], {"0": "partial"})
        self.assertEqual(inspect(current), [])
        self.assertIn("部分支持", report.markdown(current))
        self.store.review(self.job, current["version"], 0, "clear")
        self.assertEqual(inspect(self.packet()), [])
        self.assertEqual(self.packet()["reviews"], {})

    def test_duplicate_keys_in_a_file_cannot_override_an_audited_record(self):
        self.create()
        self.drain()
        original = json.dumps(self.packet())
        path = Path(self.path).with_suffix(".json")
        path.write_text('{"status":"cancelled",' + original[1:])
        with redirect_stderr(StringIO()), self.assertRaises(SystemExit) as rejected:
            checked_file(argparse.ArgumentParser(), path)
        self.assertEqual(rejected.exception.code, 2)

    def test_consistency_not_just_hash(self):
        self.create()
        self.drain()
        good = self.packet()
        self.assertFalse(inspect(good))
        mutations = [
            (lambda d: d["evidence"][0].update(text="捏造"), "evidence"),
            (lambda d: d.update(report="捏造"), "render"),
            (lambda d: d["events"].pop(1), "sequence"),
            (lambda d: d["usage"].update(input=123), "usage"),
            (lambda d: d["reviews"].update({"0": "supported"}), "reviews"),
        ]
        for edit, field in mutations:
            bad = copy.deepcopy(good)
            edit(bad)
            self.assertIn("checksum", inspect(bad))
            bad.pop("checksum")
            bad["checksum"] = fingerprint(bad)
            self.assertIn(field, inspect(bad))

    def test_network_action_requires_approval_receipt(self):
        self.create(topic="retrieval", source="arxiv")
        self.runner = Runner(
            self.store,
            search=lambda *args: [
                dict(title="Example", text="Evidence text", url="https://arxiv.org/abs/2601.00001")
            ],
        )
        self.drain()
        self.command("approve")
        self.drain()
        packet = self.packet()
        self.assertEqual(inspect(packet), [])
        next(e for e in packet["events"] if e.get("granted"))["granted"] = False
        self.assertIn("tool-without-approval", inspect(packet))

    def test_rehashed_records_cannot_rewrite_the_plan_query_or_read_order(self):
        self.create()
        self.drain()
        original = self.packet()
        self.assertFalse(inspect(original))
        for edit, field in [
            (lambda p: p.update(plan=["改写的目标"]), "plan"),
            (lambda p: p["queries"][0].update(query="另一个查询"), "queries"),
            (lambda p: p["queries"][0].update(ids=[]), "discovery"),
            (lambda p: p["queries"].extend(p["queries"]), "queries"),
            (lambda p: p["events"][1].update(step=42), "steps"),
            (lambda p: p.update(status="failed"), "status"),
            (lambda p: p["candidates"].append(copy.deepcopy(p["candidates"][0])), "documents"),
        ]:
            with self.subTest(field=field):
                record = copy.deepcopy(original)
                edit(record)
                record.pop("checksum")
                record["checksum"] = fingerprint(record)
                errors = inspect(record)
                self.assertNotIn("checksum", errors)
                self.assertIn(field, errors)

    def test_denied_search_cannot_be_relabelled_as_a_success(self):
        self.create("agent memory", source="arxiv")
        self.drain()
        self.command("deny")
        self.command("run")
        self.drain()
        packet = self.packet()
        self.assertEqual(inspect(packet), [])
        packet["queries"][0].pop("denied")
        self.assertIn("queries", inspect(packet))

    def test_local_finish_preserves_spaces_in_decision_receipt_and_export(self):
        text = "  巡检记录保留 14 天。\n"
        self.create(topic="巡检记录", source="notes", notes=[{"title": "文件", "text": text}])
        self.drain()
        packet = self.packet()
        self.assertEqual(inspect(packet), [])
        self.assertEqual(packet["end_reason"], "原文摘录")
        claims = [{"text": text, "refs": ["D1"]}]
        self.assertEqual(packet["claims"], claims)
        for event in packet["events"][-2:]:
            self.assertEqual(event["args"], {"claims": claims})

    def test_legacy_trimmed_pending_excerpt_is_redecided_after_restart(self):
        text = "巡检记录保留 14 天。\n"
        self.create(topic="巡检记录", source="notes", notes=[{"title": "文件", "text": text}])
        validate = agent.validate

        def legacy(state, name, args, **kwargs):
            call = validate(state, name, args, **kwargs)
            if name == "finish":
                call["args"]["claims"][0]["text"] = text.strip()
            return call

        with patch.object(agent, "validate", legacy):
            for _ in range(7):  # plan, search, read, then the old finish intent
                self.assertTrue(self.runner.cycle())
        self.runner = Runner(self.store)
        self.drain()
        packet = self.packet()
        self.assertEqual(inspect(packet), [])
        self.assertEqual(packet["claims"][0]["text"], text)
        self.assertEqual(
            [e["kind"] for e in packet["events"][-4:]],
            ["decision", "rejected", "decision", "tool"],
        )

    def test_document_offsets_include_leading_spaces(self):
        text = " \n" + "未选段落。" * 130 + "测试重点：保留源文件的精确偏移。"
        spec = Study(topic="测试重点", source="notes", notes=[{"title": "文件", "text": text}])
        self.job = self.store.create(spec, run=True)
        s = self.drain()
        self.assertTrue(s["evidence"])
        for e in s["evidence"]:
            self.assertEqual(text[e["offset"] + e["start"] : e["offset"] + e["end"]], e["text"])

    @skipUnless(
        (Path(__file__).parents[1] / "reports/qwen-round5/manifest.json").is_file(),
        "Optional historical evaluation archive",
    )
    def test_number_in_saved_document_but_hidden_from_the_deciding_model(self):
        root = Path(__file__).parents[1] / "reports/qwen-round5"
        packet = json.loads((root / "private.json").read_bytes())
        self.assertEqual(inspect(packet), [])
        packet["events"][-2]["context"]["spans"]["D1"] = [0, 3]
        problems = inspect(packet)
        self.assertIn("visible-quantities", problems)
        self.assertNotIn("visible-spans", problems)

    @skipUnless(
        (Path(__file__).parents[1] / "reports/qwen-round5/manifest.json").is_file(),
        "Optional historical evaluation archive",
    )
    def test_model_decision_needs_a_receipt_even_after_recomputing_totals(self):
        root = Path(__file__).parents[1] / "reports/qwen-round5"
        packet = json.loads((root / "tool.json").read_bytes())
        decision = next(e for e in packet["events"] if e["kind"] == "decision")
        for field, value in decision.pop("usage").items():
            packet["usage"][field] -= value
        del packet["checksum"]
        packet["checksum"] = fingerprint(packet)
        self.assertEqual(inspect(packet), ["usage"])

    @skipUnless(
        (Path(__file__).parents[1] / "reports/qwen-round5/manifest.json").is_file(),
        "Optional historical evaluation archive",
    )
    def test_usage_is_checked_per_request_even_if_totals_agree(self):
        root = Path(__file__).parents[1] / "reports/qwen-round5"
        packet = json.loads((root / "tool.json").read_bytes())
        first, second, *_ = [e["usage"] for e in packet["events"] if "usage" in e]
        delta = first["input"] + 1
        first["input"] -= delta
        second["input"] += delta
        self.assertIn("usage", inspect(packet))

    def test_all_archived_model_exports_are_still_readable(self):
        root = Path(__file__).parents[1] / "reports"
        for path in root.rglob("*.json"):
            packet = json.loads(path.read_bytes())
            if isinstance(packet, dict) and packet.get("format") == "yanji.research/2":
                with self.subTest(path=path.name):
                    self.assertEqual(inspect(packet), [])

    @skipUnless(
        (Path(__file__).parents[1] / "reports/qwen-round5/manifest.json").is_file(),
        "Optional historical evaluation archive",
    )
    def test_review_hint_does_not_rewrite_or_block_a_model_report(self):
        root = Path(__file__).parents[1] / "reports/qwen-round5"
        packet = json.loads((root / "private.json").read_bytes())
        packet["topic"] = "项目预算和财务情况应在何处归档？"
        new = copy.deepcopy(packet)
        cue = report.review_hint(packet)
        self.assertEqual(cue["ref"], "D1")
        self.assertEqual(packet, new)
        self.assertIn("核对提示", report.markdown(packet))
        packet["review_hint"] = cue
        self.assertNotIn("review-hint", inspect(packet))
        packet["review_hint"]["matched"] += 1
        self.assertIn("review-hint", inspect(packet))

    @skipUnless(
        (Path(__file__).parents[1] / "reports/qwen-round5/manifest.json").is_file(),
        "Optional historical evaluation archive",
    )
    def test_review_hint_scope_excludes_unvalidated_document_types(self):
        data = json.loads(
            (Path(__file__).parents[1] / "reports/qwen-round5/private.json").read_bytes()
        )
        data["topic"] = "科研设备的归还手续由哪个部门负责？"
        self.assertIsNotNone(report.review_hint(data))
        for change in (
            {"end_reason": "原文摘录"},
            {"source": "library"},
            {"topic": "Other topics"},
            {"evidence": []},
            {"evidence": data["evidence"] * 2},
            {"evidence": [{**data["evidence"][0], "offset": 450}]},
            {"evidence": [{**data["evidence"][0], "origin": "memory"}]},
            {"candidates": [{**data["candidates"][0], "text": "更多内容"}]},
        ):
            self.assertIsNone(report.review_hint({**data, **change}))

    def test_local_query_repair_never_becomes_a_network_query(self):
        self.create(topic="如何控制上下文长度", model=True)
        s = self.store.get(self.job, internal=True)
        s.update(
            plan=["上下文"], invalid=1, queries=[{"query": "长度", "ids": [], "tool": "search"}]
        )
        self.assertEqual(agent.recovery_query(s), "上下文")
        s["source"] = "wiki"
        self.assertIsNone(agent.recovery_query(s))

    def test_dynamic_schema(self):
        from yanji.model import build_context

        self.create(model=True)
        s = self.store.get(self.job, internal=True)
        for name, args in [
            ("plan", {"questions": ["如何恢复"]}),
            ("search", {"query": "中断恢复"}),
        ]:
            agent.apply(s, agent.validate(s, name, args))
        payload, _ = build_context(s)
        self.assertEqual([t["function"]["name"] for t in payload["tools"]], ["read"])
        options = payload["tools"][0]["function"]["parameters"]["properties"]["id"]["enum"]
        self.assertEqual(options, [d["id"] for d in s["candidates"]])
