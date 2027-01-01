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
