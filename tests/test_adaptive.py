"""Adaptive retrieval does not use benchmark metadata or model calls."""

import unittest

from tests.test_projects import SHA, archive
from yanji.projects import adaptive, indexing, investigation
from yanji.projects.investigation_tools import Toolbox


def project(code):
    return indexing.analyze("demo/app", SHA, archive({"api.py": code}))


class Ranking(unittest.TestCase):
    def test_inherited_stub_and_long_method(self):
        code = "class Parent:\n    def transform(self, x):\n        raise NotImplementedError\n"
        code += "class Child(Parent):\n    def transform(self, x):\n"
        code += "        x += 1\n" * 60 + "        return x\n"
        src = indexing.Sources(project(code))
        refs = adaptive.retrieve(src, "Child.transform", 2)
        self.assertEqual(len(refs), 2)
        self.assertEqual({adaptive.index(src)[r].owner for r in refs}, {"Child"})
        self.assertIn("return x", src.body(refs[-1]))

    def test_keeps_real_return_but_not_comments(self):
        x = project(
            "def copy_value(x):\n    # return fake\n    if x:\n        return x\n    return None\n"
        )
        box = Toolbox(x)
        lines = adaptive.lines(box, next(iter(box.src.parts)), "copy_value", 20)
        self.assertEqual([a["line"] for a in lines], [3, 4, 5])

    def test_branch_question_escalates_and_keeps_first_pass(self):
        data = project(
            "def save_order(value):\n    if value:\n        return value\n    return False\n"
        )
        data["map"] = {"private": "NEVER_SEND"}
        q = "save_order 有哪些路径？"
        steps, direct = adaptive.initial(data, q)
        self.assertFalse(direct)
        self.assertTrue(adaptive.initial(data, "save_order 返回什么？")[1])
        run = dict(
            route="investigate",
            steps=steps,
            initial_count=len(steps),
            calls=1,
            max_calls=4,
            question=q,
            conclude=False,
        )
        steps.append(
            dict(
                tool="read_function",
                arg="S99",
                text="context",
                anchors=[dict(ref="S99", line=7, quote="return 7")],
            )
        )
        adaptive.continue_after_read(run)
        self.assertTrue(run["conclude"])
        req = investigation.plan(run)
        self.assertNotIn("NEVER_SEND", req.prompt)
        self.assertIn("return value", req.prompt)
        self.assertIn("return 7", req.prompt)
        self.assertEqual(req.evidence["E1"], steps[1]["anchors"][0])
        with self.assertRaises(investigation.engine.ModelError):
            investigation.apply_result(
                run,
                None,
                req,
                dict(answer="x", findings=[dict(text="x", citations=["E999"])], limitations="open"),
            )

    def test_reject_short_affirmative_conflict(self):
        self.assertTrue(adaptive.contradictory_lead(dict(answer="会。标题不会开启新章节。")))
        self.assertFalse(adaptive.contradictory_lead(dict(answer="若存在返回真，否则不会执行。")))

    def test_condition_and_write_after_else_survive(self):
        code = "def decide(x):\n    if x:\n        return x\n    else:\n        amount = 123\n        return amount\n"
        box = Toolbox(project(code))
        rows = adaptive.lines(box, next(iter(box.src.parts)), "decide", 3)
        self.assertTrue({4, 5} <= {a["line"] for a in rows})

    def test_final_context_keeps_indentation_and_break(self):
        code = "def collect(items):\n    for item in items:\n        if item:\n            break\n    return items\n"
        x = project(code)
        steps, _ = adaptive.initial(x, "collect 方法")
        req = investigation.plan(
            dict(
                route="direct", steps=steps, question="collect", calls=0, max_calls=4, conclude=True
            )
        )
        self.assertIn("            break", req.prompt)
        self.assertRegex(req.prompt, r"E[0-9] {6}return items")
