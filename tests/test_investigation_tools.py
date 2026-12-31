"""Synthetic snapshots only. No project database, model or downloaded source."""

import copy
import unittest

from tests.test_project_tracing import SCRIPT, ref, snapshot
from yanji.projects.indexing import parser_for
from yanji.projects.investigation_tools import MAX_ANCHORS, MAX_LINE, MAX_REFS, MAX_TEXT, Toolbox


class EvidenceTestCase(unittest.TestCase):
    def setUp(self):
        self.data = snapshot(
            **{
                "tasks.py": '''def dispatch():
    # accept(order)
    """
    accept(order)
    """
    status = "accept(order)"
    reject_or_accept(order)
    acceptAll(order)
    Accept(order)
    accept(order)
    raise RuntimeError("Do not execute snapshot files")
'''
            }
        )
        self.data["profile"] = {"text": "PRIVATE_USER_DATA"}
        self.data["history"] = ["PRIVATE_USER_DATA"]
        self.box = Toolbox(self.data)
        self.key = self.data["chunks"][0]["id"]

    def check_evidence(self, data, result):
        self.assertEqual(set(result) - {"paths"}, {"summary", "refs", "text", "anchors"})
        self.assertLessEqual(len(result["text"]), MAX_TEXT)
        self.assertLessEqual(len(result["refs"]), MAX_REFS)
        self.assertLessEqual(len(result["anchors"]), MAX_ANCHORS)
        parts = {c["id"]: c for c in data["chunks"]}
        self.assertTrue(set(result["refs"]) <= parts.keys())
        seen = set()
        for anchor in result["anchors"]:
            key, n = anchor["ref"], anchor["line"]
            self.assertIn(key, result["refs"])
            self.assertNotIn((key, n), seen)
            seen.add((key, n))
            part = parts[key]
            self.assertLessEqual(part["start"], n)
            self.assertLessEqual(n, part["end"])
            raw = data["files"][part["file"]]["lines"][n - 1]
            self.assertTrue(raw.strip())
            self.assertLessEqual(len(raw), MAX_LINE)
            self.assertEqual(anchor["quote"], raw)


class ToolTests(EvidenceTestCase):
    def test_exact_reference_masking_and_case(self):
        r = self.box.run("find_references", "accept")
        self.check_evidence(self.data, r)
        self.assertEqual([a["quote"] for a in r["anchors"]], ["    accept(order)"])
        self.assertEqual(r["text"].count("accept("), 1)
        self.assertFalse(self.box.run("find_references", "order2")["refs"])

    def test_no_record_access_or_source_mutation(self):
        before = copy.deepcopy(self.data)
        for tool, arg in (
            ("search_code", "PRIVATE_USER_DATA"),
            ("find_references", "PRIVATE_USER_DATA"),
            ("read_function", self.key),
            ("analyze_branches", self.key),
            ("trace_calls", self.key),
        ):
            r = self.box.run(tool, arg)
            self.assertNotIn("PRIVATE_USER_DATA", repr(r))
            self.check_evidence(self.data, r)
            if arg == self.key:
                self.assertIn(self.key, r["refs"])
            else:
                self.assertEqual(r["refs"], [])
        self.assertEqual(self.data, before)

    def test_no_path_regex_or_foreign_reference_inputs(self):
        for tool, arg in (
            ("__init__", "S1"),
            ([], self.key),
            ("search_code", None),
            ("search_code", " "),
            ("search_code", "x" * 1501),
            ("find_references", "obj.run"),
            ("find_references", ".*"),
            ("read_function", "S99999"),
            ("read_function", "../tasks.py"),
            ("analyze_branches", "S1 S2"),
            ("trace_calls", "S1; exit"),
        ):
            with self.subTest(tool=tool, arg=str(arg)[:30]), self.assertRaises(ValueError):
                self.box.run(tool, arg)

    def test_whole_lines_only_and_bounded_results(self):
        data = snapshot(
            **{
                "events.lua": "--[[\n"
                + "  log(fake)\n" * 54
                + "]]\n"
                + "publish('"
                + "a" * 400
                + "')\n"
                + "publish(event)\n" * 420
            }
        )
        box = Toolbox(data)
        self.assertEqual(box.run("find_references", "fake")["refs"], [])
        for r in (box.run("find_references", "publish"), box.run("read_function", "S3")):
            self.check_evidence(data, r)
            self.assertEqual(len(r["anchors"]), MAX_ANCHORS)
            self.assertTrue(all(a["quote"] == "publish(event)" for a in r["anchors"]))
        self.assertIn("节选", box.run("find_references", "publish")["text"])

    def test_domain_search_finds_executable_call(self):
        data = snapshot(**{"queue.py": "def consume():\n    ack(record)\n"})
        result = Toolbox(data).run("search_code", "何时确认消息")
        self.check_evidence(data, result)
        self.assertEqual(result["anchors"][0]["quote"], "    ack(record)")

    def test_redis_lua_dispatch_is_searchable_but_not_an_identifier(self):
        data = snapshot(
            **{
                "stream.lua": """-- redis.call('xadd', fake)
local fake = "redis.call('xadd', fake)"; redis.call('get', key)
redis.call('XADD', key, value)"""
            }
        )
        box = Toolbox(data)
        result = box.run("search_code", "xadd")
        self.check_evidence(data, result)
        self.assertEqual([a["line"] for a in result["anchors"]], [3])
        self.assertFalse(box.run("find_references", "XADD")["refs"])


HANDLER = """class Handler {
    void entry() { deliver(); }
    void deliver() {
        if (invalid) {
            deadLetter();
            ack();
            return;
        }
        if (done ||
            cancelled) {
            ack();
            return;
        }
        boolean sent = send();
        if (sent) {
            ack();
            return;
        }
        log.warn("failed",
            message.getId());
        if (attempts >= maxRetry) {
            deadLetter();
            ack();
        }
    }
    void ack() {}
    void deadLetter() {}
    boolean send() { return true; }
}"""


@unittest.skipUnless(parser_for("Java"), "requires optional Java parser")
class JavaTests(EvidenceTestCase):
    def test_four_confirmation_sites_and_five_paths(self):
        data = snapshot(**{"Handler.java": HANDLER})
        key = ref(data, "Handler.java", "deliver")
        box = Toolbox(data)
        for tool in ("read_function", "analyze_branches", "trace_calls", "find_references"):
            r = box.run(tool, "ack" if tool == "find_references" else key)
            self.check_evidence(data, r)
            sites = {a["line"] for a in r["anchors"] if a["ref"] == key}
            self.assertTrue({6, 11, 16, 23} <= sites)
            self.assertTrue(sites.isdisjoint({19, 20}))
            if tool in ("read_function", "analyze_branches"):
                self.assertTrue({4, 9, 10, 14, 15, 21} <= sites)
        result = box.run("analyze_branches", key)
        text = result["text"]
        self.assertIn("反例候选 · 同名调用 ack 位于 L6、L11、L16、L23", text)
        paths = [s for s in text.splitlines() if s.startswith("路径")]
        self.assertEqual(len(paths), 5)
        self.assertNotIn("send()", paths[0])
        self.assertIn("return", paths[0])
        self.assertIn("ack()", paths[2])
        self.assertIn("C3=假 C4=真", paths[3])
        self.assertIn("deadLetter()", paths[3])
        self.assertIn("send()", paths[4])
        self.assertNotIn("ack()", paths[4])
        self.assertNotIn("deadLetter()", paths[4])
        self.assertNotIn("反例候选 · 同名调用 getId", text)
        details = result["paths"]
        self.assertEqual([path["exit"] for path in details], [7, 12, 17, None, None])
        self.assertEqual(details[2]["checks"][-1], {"line": 15, "text": "sent", "value": True})
        self.assertEqual(
            [c["line"] for path in details for c in path["calls"] if c["name"] == "ack"],
            [6, 11, 16, 23],
        )
        self.assertEqual(details[3]["calls"][-1], {"name": "ack", "line": 23})
        self.assertEqual(result, box.run("analyze_branches", key))

    def test_conditional_calls_are_not_guaranteed_and_throw_is_terminal(self):
        code = """class Test {
    void check() {
        if (ready && valid()) {
            throw new IllegalArgumentException();
        }
        commit();
    }
}"""
        data = snapshot(**{"Test.java": code})
        result = Toolbox(data).run("analyze_branches", ref(data, "Test.java", "check"))
        failed, succeeded = result["paths"]
        self.assertEqual(failed["exit"], 4)
        self.assertEqual(failed["calls"], [])
        self.assertEqual(succeeded["calls"], [{"line": 6, "name": "commit"}])
        self.assertIsNone(succeeded["exit"])

    def test_do_not_expose_partial_paths(self):
        for body in (
            "\n".join(f"if (flag{i}) run{i}();" for i in range(4)),
            "if (flag) {\n" + "runTask();\n" * 21 + "}",
            "if (flag) {\n" + ('result = "' + "x" * 430 + '";\n') * 10 + "}",
        ):
            with self.subTest(body=body[:20]):
                data = snapshot(**{"Test.java": "class Test {\nvoid step(){\n" + body + "\n}\n}"})
                result = Toolbox(data).run("analyze_branches", ref(data, "Test.java", "step"))
                self.check_evidence(data, result)
                self.assertNotIn("paths", result)

    def test_static_trace_distinguishes_real_calls_and_event_inference(self):
        data = snapshot(**SCRIPT)
        box = Toolbox(data)
        writer = ref(data, "Writer.java", "enqueue")
        reader = ref(data, "Reader.java", "poll")
        for root, direction in ((writer, "下游"), (reader, "上游")):
            r = box.run("trace_calls", root)
            self.check_evidence(data, r)
            self.assertIn(direction, r["text"])
            self.assertIn("推断·同一 Stream 读写", r["text"])
            self.assertIn(reader, r["refs"])
            self.assertTrue(any("xadd" in a["quote"] for a in r["anchors"]))

    def test_unsupported_control_flow_is_not_simulated(self):
        data = snapshot(**{"Loop.java": "class Loop { void work() { while (ready) ack(); } }"})
        key = ref(data, "Loop.java", "work")
        r = Toolbox(data).run("analyze_branches", key)
        self.assertIn("复杂控制流", r["text"])
        self.assertEqual(r["anchors"], [])
