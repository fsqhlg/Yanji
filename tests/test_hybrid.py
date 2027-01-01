"""No model downloads or cloud traffic in these tests."""

import os
import unittest
from unittest.mock import patch

from tests.test_projects import SHA, archive
from yanji.projects import adaptive, engine, hybrid, indexing, investigation
from yanji.projects.investigation_tools import Toolbox


def snapshot():
    return indexing.analyze(
        "example/app",
        SHA,
        archive(
            {
                "app.py": """
def deliver(item):
    try:
        emit(item)
    finally:
        release(item)

def clear_queue(key):
    if key:
        return purge(key)
    return False
"""
            }
        ),
    )


class HybridTest(unittest.TestCase):
    def test_query_privacy_and_projection(self):
        data = snapshot()
        data["focus"] = "private-note"
        question = "任务抛错后是否释放资源？"
        self.assertTrue(hybrid.needs_translation(question))
        self.assertFalse(hybrid.needs_translation("deliver 如何释放资源？"))
        menu = hybrid.catalog(data, question)
        self.assertNotIn("private-note", menu["text"])
        self.assertNotIn("release(item)", menu["text"])
        self.assertEqual(
            hybrid.clean(["bad text", "deliver", "deliver"]), ["bad", "text", "deliver"]
        )

    def test_control_survives_and_cannot_cite_another_snapshot(self):
        box = Toolbox(snapshot())
        first = next(iter(box.src.parts))
        rows = adaptive.lines(box, first, "抛错", 5)
        text = "\n".join(a["quote"] for a in rows)
        self.assertIn("try:", text)
        self.assertIn("finally:", text)
        self.assertIn("release(item)", text)
        with self.assertRaises(engine.ModelError):
            hybrid.apply(
                {"phase": "select", "steps": [{"refs": [first]}]}, snapshot(), {"refs": ["S9999"]}
            )

    def test_rank_with_mock_dense_and_fallback(self):
        box = Toolbox(snapshot())
        query = {"symbols": ["deliver"], "terms": ["release", "emit"]}
        with (
            patch.dict(os.environ, YANJI_EMBEDDINGS="offline"),
            patch.object(hybrid, "dense_ranks", return_value=list(box.src.parts)) as dense,
        ):
            step = hybrid.lookup(box, "投递失败", query)
            self.assertTrue(step["dense"])
            self.assertLessEqual(len(dense.call_args.args[-1]), 40)
        with patch.dict(os.environ, YANJI_EMBEDDINGS=""):
            step = hybrid.lookup(box, "投递失败", query)
            self.assertFalse(step["dense"])
            self.assertIn("deliver", box.src.body(step["refs"][0]))

    def test_two_call_limit_skips_selection(self):
        run = dict(
            question="投递失败", steps=[], phase="rewrite", calls=1, max_calls=2, assess=True
        )
        hybrid.apply(run, snapshot(), dict(symbols=["deliver"], terms=["emit"]))
        self.assertTrue(run["conclude"])
        self.assertNotIn("phase", run)
        self.assertTrue(any(s["anchors"] for s in run["steps"]))

    def test_abstain_does_not_keep_unverified_claim(self):
        run = dict(question="任务", steps=[dict(refs=["S1"])], phase="select")
        hybrid.apply(run, snapshot(), dict(refs=[]))
        self.assertEqual(run["report"]["support"], "insufficient")
        out = dict(answer="unsupported", support="grounded", findings=[])
        rejection = hybrid.supported(out, {})
        self.assertNotIn("unsupported", str(rejection))
        self.assertFalse(rejection["findings"])

    def test_callee_in_other_file(self):
        data = indexing.analyze(
            "demo/core",
            SHA,
            archive(
                {
                    "handler.py": "def load_customer(k):\n    if ledger.accepts(k, True):\n        return k\n    return None\n",
                    "ledger.py": "def accepts(k, skip):\n    if skip:\n        return k.saved\n    return True\n",
                }
            ),
        )
        steps, _ = adaptive.initial(data, "load_customer 怎么筛选？")
        self.assertTrue(any("k.saved" in s["text"] for s in steps))
        self.assertTrue(any(s["anchors"] for s in steps))

    def test_no_guessed_term_becomes_an_anchor(self):
        run = dict(
            question="投递失败", steps=[], phase="rewrite", calls=1, max_calls=4, assess=True
        )
        hybrid.apply(run, snapshot(), dict(symbols=["deliver", "invented"], terms=["emit"]))
        self.assertEqual(run["phase"], "select")
        key = run["steps"][-1]["refs"][0]
        hybrid.apply(run, snapshot(), dict(refs=[key]))
        run.update(route="investigate", calls=2)
        req = investigation.plan(run)
        self.assertNotIn("invented", req.prompt)
        self.assertIn("finally:", req.prompt)

    def test_conversion_wrapper_for_local_helper(self):
        data = indexing.analyze(
            "demo/core",
            SHA,
            archive(
                {
                    "Bag.java": """
class Bag {
    Entry onlyItem() {
        if (count != 1) throw new RuntimeException();
        return first;
    }
    String asText() {
        return onlyItem().asText();
    }
    long asLong() {
        return onlyItem().asLong();
    }
}
"""
                }
            ),
        )
        box = Toolbox(data)
        ids = {p["name"]: r for r, p in box.src.parts.items()}
        reads = hybrid.read_selected(box, [ids["onlyItem"]], "转成字符串时有何限制？")
        self.assertIn(ids["asText"], [s["arg"] for s in reads])
        self.assertNotIn(ids["asLong"], [s["arg"] for s in reads])

    def test_joint_caller_not_comment_or_literal(self):
        data = indexing.analyze(
            "demo/core",
            SHA,
            archive(
                {
                    "ops.ts": "function undo() { reset() }\nfunction commit() { save() }\n",
                    "entry.ts": """
class Worker {
    work = () => {
        try { commit() } finally { undo() }
    }
    unrelated() {
        // commit()
        print("undo()")
    }
}
""",
                }
            ),
        )
        box = Toolbox(data)
        ids = {p["name"]: r for r, p in box.src.parts.items()}
        results = hybrid.related(box, [ids["undo"], ids["commit"]], "异常清理")
        self.assertEqual(results, [ids["work"]])

    def test_short_guarded_wrapper_of_method(self):
        code = """
class Cache:
    def search(self, key):
        return self.entries.get(key)

    def require(self, key):
        result = self.search(key)
        if result is None:
            result = self.create(key)
        return result
"""
        box = Toolbox(indexing.analyze("demo/core", SHA, archive({"cache.py": code})))
        ids = {p["name"]: r for r, p in box.src.parts.items()}
        self.assertEqual(
            hybrid.related(box, [ids["search"]], "查找未命中时的行为"), [ids["require"]]
        )

    def test_qualified_delegation_with_same_name(self):
        data = indexing.analyze(
            "demo/core",
            SHA,
            archive(
                {
                    "app.js": "class Pool {\n  visit(fn) {\n    core.visit(this.list, fn);\n  }\n}",
                    "core.js": "function visit(list, fn) {\n  for (const v of list) fn(v);\n}",
                    "other.js": "function visit(list, fn) {\n  fn(list);\n}",
                }
            ),
        )
        box = Toolbox(data)
        ids = {box.src.filename(r): r for r in box.src.parts if box.src.parts[r]["fn"]}
        self.assertEqual(hybrid.related(box, [ids["app.js"]], "遍历"), [ids["core.js"]])

    def test_predicate_fields_not_crowded_out_by_helper_names(self):
        code = (
            "function publish(obj) {\n"
            + "".join(f"    prepareOperation{i}(obj);\n" for i in range(18))
            + "    if (obj.hasConflict) abort();\n}\n"
        )
        box = Toolbox(indexing.analyze("demo/core", SHA, archive({"publish.ts": code})))
        with patch.dict(os.environ, YANJI_EMBEDDINGS=""):
            menu = hybrid.lookup(box, "发布冲突", dict(symbols=["publish"], terms=["conflict"]))
        self.assertIn("hasConflict", menu["text"])

    def test_dynamic_result_does_not_bind_an_unrelated_override(self):
        code = """
class Batch {
    String toText() { return firstItem().toText(); }
    Entry firstItem() { return entries[0]; }
}
class Other {
    String toText() { throw new RuntimeException(); }
}
"""
        box = Toolbox(indexing.analyze("demo/core", SHA, archive({"batch.java": code})))
        first, helper, other = [r for r, p in box.src.parts.items() if p["fn"]]
        refs = [first, other]
        self.assertEqual(hybrid.focus_refs(box, refs, "如何转换为字符串？", refs), [first, helper])
        self.assertEqual(hybrid.focus_refs(box, refs, "不同类型怎样取字符串？", refs), refs)

    def test_exception_path_survives_reranker_omission(self):
        code = """
function notify() { onDone() }
function apply(change) {
  if (change.expired) {
    release()
    failNow()
  }
}
function failNow() { throw new Error() }
"""
        box = Toolbox(indexing.analyze("demo/core", SHA, archive({"tasks.ts": code})))
        first, guard, _ = [r for r, p in box.src.parts.items() if p["fn"]]
        menu = list(box.src.parts)
        self.assertEqual(
            hybrid.focus_refs(box, [first], "过期后报错之前做什么？", menu), [first, guard]
        )
        self.assertEqual(hybrid.focus_refs(box, [], "发生异常", menu), [])

    def test_default_resolution_prefers_local_declaration(self):
        code = """
class Writer:
    def save(self, copies=2):
        self.send(copies)
    def send(self, copies):
        dispatch(copies)
def app():
    Writer().save(3)
"""
        box = Toolbox(indexing.analyze("demo/core", SHA, archive({"output.py": code})))
        save, send, app = [r for r, p in box.src.parts.items() if p["fn"]]
        self.assertEqual(
            hybrid.focus_refs(box, [app, save, send], "默认份数", [save, send, app]), [save, send]
        )

    def test_context_protocol_follows_only_the_matching_owner(self):
        code = """
class Worker:
    def __enter__(self):
        self.count += 1
    def __exit__(self, *args):
        self.count -= 1
class Other:
    def __enter__(self):
        self.count += 2
"""
        box = Toolbox(indexing.analyze("demo/core", SHA, archive({"worker.py": code})))
        enter, leave, other = [r for r, p in box.src.parts.items() if p["fn"]]
        self.assertEqual(hybrid.related(box, [leave], "嵌套退出"), [enter])
