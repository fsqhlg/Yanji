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

    def test_defaults_and_multiline_predicates_from_real_implementation(self):
        data = project("""
class Directory:
    @typing.overload
    def resolve(self, key: str, cache: bool = ...) -> str: ...

    def resolve(self, key, cache=True):
        if not self._allowed(key):
            return None
        return self.entries[key]

    def _allowed(self, key):
        return (
            self.entries is not None
            and key in self.entries
            and self.entries[key] is not BLOCKED
        )
""")
        steps, _ = adaptive.initial(data, "Directory.resolve 的默认参数与拒绝条件是什么？")
        self.assertIn("cache=True", steps[1]["text"])
        self.assertIn("and self.entries[key] is not BLOCKED", "\n".join(s["text"] for s in steps))
        self.assertNotIn("@typing.overload", steps[1]["text"])

    def test_repeated_checks_before_writes_and_inside_callback(self):
        code = (
            "function submit(job) {\n  check(job);\n"
            + "  job.part = next(job);\n" * 23
            + "  return run(job).then(function done(result) {\n"
            + "    check(job);\n    return store(result);\n  });\n}\n"
        )
        data = indexing.analyze("demo/app", SHA, archive({"queue.js": code}))
        steps, _ = adaptive.initial(data, "submit 中 job 检查和写入的顺序？")
        req = investigation.plan(
            dict(
                route="direct", steps=steps, question="submit", calls=0, max_calls=4, conclude=True
            )
        )
        self.assertEqual(req.prompt.count("check(job);"), 2)
        self.assertLess(req.prompt.rindex("check(job);"), req.prompt.index("store(result)"))

    def test_function_values_keep_class_and_continuation(self):
        data = indexing.analyze(
            "demo/app",
            SHA,
            archive(
                {
                    "services.ts": "class Service {\n  launch: Action = (arg) => {\n"
                    + "    notify(arg)\n" * 58
                    + "    return arg\n  }\n  count = 1\n}\n",
                    "jobs.js": "const start = () => send();\nclass Pool {\n  stop = () => close();\n}\n",
                }
            ),
        )
        src = indexing.Sources(data)
        units = adaptive.index(src)
        self.assertEqual(
            {p["name"] for p in src.parts.values() if p["fn"]}, {"launch", "start", "stop"}
        )
        refs = [k for k, v in src.parts.items() if v["name"] == "launch"]
        self.assertEqual(len(refs), 2)
        self.assertEqual({(units[r].owner, units[r].method_start) for r in refs}, {("Service", 2)})
        self.assertTrue(all(units[r].member for r in refs))
