"""Static path checks over synthetic snapshots, no live repositories or providers."""

import unittest

from tests.test_project_tracing import ref, snapshot
from yanji.projects import branches, explorer, investigation
from yanji.projects.indexing import parser_for
from yanji.projects.investigation_tools import Toolbox


def router(first="left", second="right"):
    data = snapshot(
        **{
            "Left.java": "class Left {void ack(){}}",
            "Right.java": "class Right {void ack(){}}",
            "Router.java": f"""class Router {{
 Left left;
 Right right;
 void process(boolean ok) {{
   /* 确认 */ if (ok) {{ {first}.ack(); return; }} else {second}.ack();
   right.ack();
 }}
}}""",
        }
    )
    data["map"] = {"steps": []}
    return data, ref(data, "Router.java", "process")


@unittest.skipUnless(parser_for("Java"), "requires optional Java parser")
class CallSites(unittest.TestCase):
    def check_paths(self, data, key):
        trace = explorer.inspect_trace(data, key)
        paths = trace["branches"]["paths"]
        self.assertEqual(len(paths), 2)
        claim = dict(kind="audit", claim="只有失败时才确认消息", refs=[key])
        branches.attach_checks(data, [claim])
        result = Toolbox(data).run("analyze_branches", key)
        self.assertEqual(len(result["paths"]), 2)
        check = investigation._branch_check(dict(arg=key, **result), "只有失败时才调用 ack 吗？")
        return trace, claim, check

    def test_do_not_attribute_different_or_unresolved_receivers_to_one_method(self):
        for a, b in (("left", "right"), ("right", "left"), ("other", "right"), ("right", "other")):
            with self.subTest(first=a, second=b):
                data, key = router(a, b)
                trace, claim, check = self.check_paths(data, key)
                self.assertNotIn("witness", claim)
                self.assertIsNone(check)
                paths = trace["branches"]["paths"]
                self.assertTrue(
                    all("target" not in c for p in paths for s in p["steps"] for c in s["calls"])
                )
                row = data["files"][next(c["file"] for c in data["chunks"] if c["id"] == key)][
                    "lines"
                ][4].encode()
                sites = [e for e in trace["edges"] if e["line"] == 5]
                self.assertEqual(len(sites), 1 if "other" in (a, b) else 2)
                for edge in sites:
                    target = edge["target"]
                    prefix = b"left." if target == ref(data, "Left.java", "ack") else b"right."
                    self.assertEqual(edge["byte_column"], row.index(prefix) + len(prefix))

    def test_same_target_retains_witness_and_handles_missing_edge_conservatively(self):
        data, key = router("right")
        trace, claim, check = self.check_paths(data, key)
        self.assertEqual(claim["witness"]["target"], ref(data, "Right.java", "ack"))
        self.assertEqual([r["sites"] for r in check["rows"]], [[5], [5, 6]])
        partial = branches.analyze_branches(data, key, trace["edges"][1:])
        self.assertFalse(
            any(c.get("target") for p in partial["paths"] for s in p["steps"] for c in s["calls"])
        )


@unittest.skipUnless(parser_for("Java"), "requires optional Java parser")
class ReportContext(unittest.TestCase):
    def plan(self, body):
        data = snapshot(
            **{
                "Relay.java": "class Relay {\n    void relay(boolean ready, boolean retry) {\n"
                + body
                + "\n    }\n    void save(String text) {}\n    void ack() {}\n}"
            }
        )
        key = ref(data, "Relay.java", "relay")
        question = "只有 ready 成立时才会调用 ack 吗？"
        run = dict(
            question=question,
            ref=key,
            calls=0,
            max_calls=2,
            conclude=False,
            steps=investigation.initial_steps(data, question, key),
        )
        action = investigation.plan(run)
        run["calls"] += 1
        investigation.apply_result(
            run, data, action, dict(tool="analyze_branches:" + key, arg="", purpose="核对条件")
        )
        self.assertTrue(run["check"])
        return data, run, investigation.plan(run)

    def test_adaptive_branch_assessment_preserves_parser_citations_and_refusals(self):
        _, run, _ = self.plan("        if (ready) {\n            ack();\n        }")
        run.update(route="investigate", assess=True)
        req = investigation.plan(run)
        self.assertIn("support", req.schema["properties"])
        self.assertNotIn("findings", req.schema["properties"])
        for mark in ("grounded", "partial", "insufficient"):
            output = dict(answer="有条件调用", limitations="静态检查", support=mark)
            investigation.apply_result(run, None, req, output)
            report = run["report"]
            self.assertEqual(report["support"], mark)
            if mark == "insufficient":
                self.assertNotIn(output["answer"], report["answer"])
                self.assertFalse(report["findings"])
            else:
                self.assertEqual(report["findings"], list(req.evidence.values()))

    def test_report_citations_have_complete_rows_in_the_actual_request(self):
        for count in (1, 18):
            with self.subTest(padding=count):
                padding = "".join(f'        save("{i:02d}{"a" * 183}");\n' for i in range(count))
                data, run, req = self.plan(
                    padding + "        if (ready) {\n            ack();\n        }"
                )
                excerpt = req.prompt.split("源码摘录：\n")[1].split("\n静态路径核对表：")[0]
                self.assertLessEqual(len(excerpt), 3400)
                raw = data["files"][0]["lines"]
                rows = excerpt.splitlines()
                for row in rows:
                    label, _, code = row.partition(" ")
                    self.assertEqual(code, raw[int(label[1:]) - 1].strip())
                investigation.apply_result(
                    run, None, req, dict(answer="合成对照", limitations="静态检查")
                )
                for finding in run["report"]["findings"]:
                    for a in finding["anchors"]:
                        self.assertIn(f"L{a['line']} {a['quote'].strip()}", rows)

    def test_all_path_conditions_survive_export_including_multiline(self):
        from yanji.projects.review_routes import markdown
        from yanji.projects.verification import verify

        data, run, req = self.plan(
            "        if (!ready) return;\n        if (retry &&\n            ready) {\n            ack();\n        }"
        )
        self.assertNotIn("findings", req.schema["properties"])
        investigation.apply_result(run, None, req, dict(answer="合成对照", limitations="静态检查"))
        fact = run["report"]["findings"][1]
        self.assertEqual([a["line"] for a in fact["anchors"]], [3, 4, 5, 6])
        self.assertIn("!ready", fact["text"])
        self.assertIn("retry", fact["text"])
        run.update(model="fixture", tokens=0)
        md = markdown(data, run, verify(data, run) | dict(notes={}))
        section = md.split("## 依据 2")[1].split("## 依据 3")[0]
        for n in [3, 4, 5, 6]:
            self.assertIn(f"Relay.java · L{n}", section)

    def test_required_rows_over_budget_or_incomplete_use_standard_citations(self):
        for count in (1, 18):
            with self.subTest(count=count):
                _, run, _ = self.plan("        if (ready) {\n            ack();\n        }")
                rows = [dict(ref=run["ref"], line=i, quote="x" * 219) for i in range(1, count + 1)]
                run["steps"][-1]["anchors"] = rows
                run["steps"][0]["anchors"] = []
                run["check"]["rows"][0]["sites"] = list(range(1, count + 1))
                req = investigation.plan(run)
                self.assertIn("findings", req.schema["properties"])
                self.assertTrue(req.evidence)


class EvidenceBudget(unittest.TestCase):
    def test_newlines_and_line_labels_count_toward_the_exact_limit(self):
        # 16 rows with 15 newline separators. All quotes fit the tool's line cap.
        rows = {n: dict(quote="x" * 207) for n in range(1, 17)}
        budget = investigation._path_excerpt(rows, set(rows))
        rows[16]["quote"] += "y" * (3400 - len(budget))
        self.assertEqual(len(investigation._path_excerpt(rows, set(rows))), 3400)
        rows[16]["quote"] += "z"
        self.assertIsNone(investigation._path_excerpt(rows, set(rows)))
