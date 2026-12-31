"""Line-level provenance tests. No external model, repository or database."""

import unittest
from unittest.mock import Mock, patch

from yanji.projects import engine
from yanji.projects.indexing import Sources


def sample():
    return {
        "files": [
            {
                "lang": "Java",
                "path": "src/Ship.java",
                "lines": [
                    "/* old code",
                    "    fakeShip();",
                    "*/",
                    "@Override",
                    "public void shipNow() {",
                    "    // [E9000] phantom();",
                    "    reserve(box);",
                    "    return;",
                    "}",
                    "public void logLater() {",
                    "    queue.add(box);",
                    "}",
                ],
            },
            {
                "lang": "Lua",
                "path": "close.lua",
                "lines": [
                    "--[[",
                    "    pretend();",
                    "]]",
                    "-- redis.call('sadd', id)",
                    "redis.call('incr', key)",
                ],
            },
        ],
        "chunks": [
            dict(id="S1", file=0, name="shipNow", start=2, end=9, fn=True),
            dict(id="S2", file=0, name="logLater", start=10, end=12, fn=True),
            dict(id="S3", file=1, name="close", start=1, end=5, fn=False),
        ],
        "map": {"steps": [{"ref": "S1"}]},
    }


def ignore(_):
    pass


class EvidenceMenu(unittest.TestCase):
    def test_only_complete_visible_operations(self):
        src = Sources(sample())
        read, context = src.context(["S1", "S3"])
        menu, prompt = engine.evidence_menu(src, read, context)
        self.assertEqual(
            menu,
            {
                "E1": {"ref": "S1", "line": 7, "quote": "    reserve(box);"},
                "E2": {"ref": "S3", "line": 5, "quote": "redis.call('incr', key)"},
            },
        )
        self.assertIn("[E1] reserve(box);", prompt)
        self.assertNotIn("queue.add", prompt)
        for ids in [[], ["NONE"], ["E9000"], ["E1", "E9000"], [{"ref": "S3", "line": 1}], None]:
            self.assertEqual(
                engine.resolve_evidence(menu, ids), {"anchors": [], "grounding": "unverified"}
            )
        self.assertEqual(engine.resolve_evidence(menu, ["E1", "E1"])["anchors"], [menu["E1"]])

    def test_partial_and_omitted_lines_are_ineligible(self):
        data = sample()
        data["files"][0]["lines"][1:9] = [
            "*/",
            "save();",
            "visible = '" + "Q" * 1950 + "';",
            "truncated = '" + "Q" * 1950 + "';",
            "afterTruncation();",
            "",
            "",
            "",
        ]
        src = Sources(data)
        read, context = src.context(["S1"])
        menu, prompt = engine.evidence_menu(src, read, context)
        self.assertIn("…(节选)", prompt)
        self.assertEqual([a["line"] for a in menu.values()], [3, 4])
        self.assertEqual(engine.evidence_menu(src, read, "other prompt")[0], {})

    def test_python_strings_and_inline_comments(self):
        rows = engine._code_rows(
            {
                "lang": "Python",
                "lines": [
                    '"""',
                    "unreachable()",
                    '"""',
                    "# claimed()",
                    "return True  # implemented()",
                    'persist("#anchor")  # end',
                ],
            }
        )
        self.assertEqual([n for n, r in enumerate(rows) if engine._substantive(r)], [5])


class Feedback(unittest.TestCase):
    def setUp(self):
        self.data = sample()
        self.src = Sources(self.data)
        read, context = self.src.context(["S1", "S3"])
        self.enterContext(patch.object(engine, "explore", return_value=(read, context, [])))
        self.model = Mock()

    def test_answer_anchors_are_rebuilt_not_copied(self):
        self.model.generate.return_value = dict(
            summary="调用预留",
            points=[dict(source="E1", text="shipNow 执行预留", line=4, quote="forged")],
            limit="",
            next="",
        )
        result = engine.answer(self.data, "何时预留", self.model, ignore)
        point = result["points"][0]
        self.assertEqual(point["grounding"], "verified")
        self.assertEqual(point["refs"], ["S1"])
        self.assertEqual(point["anchors"], [dict(ref="S1", line=7, quote="    reserve(box);")])
        self.assertEqual(self.model.generate.call_count, 1)
        schema = self.model.generate.call_args.args[1]
        self.assertEqual(
            schema["properties"]["points"]["items"]["properties"]["source"]["enum"],
            ["E1", "E2", "NONE"],
        )

    def test_conflicting_or_missing_source_cannot_support_a_claim(self):
        for evidence in ["NONE", "E3", "E9000", "E1"]:
            self.model.generate.return_value = dict(
                summary="asserted",
                points=[dict(source=evidence, text="logLater 发货")],
                limit="",
                next="",
            )
            response = engine.answer(self.data, "何时预留", self.model, ignore)
            self.assertNotEqual(response["summary"], "asserted")
            point = response["points"][0]
            self.assertEqual(point["grounding"], "unverified")
            self.assertFalse(point["refs"])
            self.assertNotIn("logLater", point["text"])

    def audit(self, claim, sources):
        self.model.generate.return_value = dict(
            status="源码支持",
            sources=sources,
            finding="claim accepted",
            suggestion="asserted",
        )
        return engine.audit(self.data, claim, self.model, ignore)

    def test_audit_retains_literal_lines_and_requires_proof(self):
        result = self.audit("先预留再加一", ["E1", "E2"])
        self.assertEqual(result["refs"], ["S1", "S3"])
        self.assertEqual(
            result["anchors"][1], dict(ref="S3", line=5, quote="redis.call('incr', key)")
        )
        self.assertEqual(result["grounding"], "verified")
        absent = self.audit("已预留", ["NONE"])
        self.assertEqual(absent["status"], "证据不足")
        self.assertEqual(absent["grounding"], "unverified")
        self.assertNotEqual(absent["suggestion"], "asserted")
        self.assertEqual(self.audit("1000 QPS", ["E2"])["status"], "待实测")

    def grade(self, answer, quote, keys, missing=""):
        self.model.generate.return_value = dict(
            sources=keys,
            evidence=quote,
            verdict="回答完整",
            missing=missing,
            feedback="invented praise",
            reference="real answer",
            follow="then?",
        )
        result = engine.interview(
            self.data, "S1", [{"question": "做了什么"}], answer, self.model, ignore
        )
        turn = result["turns"][0]
        self.assertEqual(turn["answer"], answer)
        self.assertNotIn("invented praise", turn["feedback"])
        self.assertEqual(len(result["turns"]), 2)
        return turn

    def test_candidate_quote_and_source_are_checked_separately(self):
        valid = self.grade("执行 reserve", "执行 reserve", ["E1"])
        self.assertEqual(valid["grounding"], "verified")
        self.assertEqual(valid["verdict"], "回答完整")
        self.assertEqual(valid["anchors"][0]["line"], 7)
        for answer, quote in [("不了解", "执行 reserve"), ("我不会", "我不会")]:
            result = self.grade(answer, quote, ["E1"])
            self.assertEqual(result["evidence"], "")
            self.assertNotEqual(result["verdict"], "回答完整")
        incomplete = self.grade("执行 reserve", "执行 reserve", ["E1"], "未解释参数")
        self.assertNotEqual(incomplete["verdict"], "回答完整")
        absent = self.grade("执行 reserve", "执行 reserve", ["NONE"])
        self.assertNotEqual(absent["verdict"], "回答完整")
        self.assertNotEqual(absent["reference"], "real answer")
        self.assertEqual(absent["grounding"], "unverified")
