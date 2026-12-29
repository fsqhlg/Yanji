"""A bookmark is permission to retrieve a specific snippet, not the whole prior job."""

import json
import os
from unittest.mock import patch

from scripts.audit import inspect
from yanji import agent, report
from yanji.context import build_context
from yanji.runner import Runner
from yanji.store import MEMORY_TTL

from .base import Case


class MemoryScope(Case):
    def setUp(self):
        super().setUp()
        self.origin = self.create(
            "蓝橡纪要",
            source="notes",
            notes=[{"title": "蓝橡纪要", "text": "蓝橡纪要的私有代号为松针。"}],
        )
        self.drain()
        self.store.remember(self.origin, "D1")
        self.entry = self.store.memories()[0]["id"]

    def new(self, **kwargs):
        return self.create("蓝橡纪要", memory=True, **kwargs)

    def packet(self):
        return report.bundle(*self.store.snapshot(self.job))

    def test_do_not_persist_copies_of_unrelated_memories(self):
        self.create("中断后的任务如何恢复", memory=True)
        scope = self.store.get(self.job, internal=True)
        self.assertEqual(set(scope["memories"][0]), {"id", "ref", "saved"})
        self.assertNotIn("松针", str(scope))
        s = self.drain()
        self.assertEqual(s["queries"][0]["ids"], [])
        self.assertNotIn("松针", str(self.store.get(self.job, internal=True)))
        self.assertNotIn("松针", str(self.packet()))

    def test_unpin_during_ranking_cannot_commit(self):
        hybrid = bool(os.getenv("YANJI_EMBEDDINGS"))
        self.new(hybrid=hybrid)
        rank = agent.fuse if hybrid else agent.rank

        def delayed(docs, query, *args):
            results = rank(docs, query, *args)
            if any("bookmark" in d for d in docs):
                self.assertTrue(results)
                self.store.forget(self.entry)
            return results

        with patch("yanji.agent.fuse" if hybrid else "yanji.agent.rank", delayed):
            s = self.drain()
        self.assertEqual(s["status"], "done")
        self.assertTrue(any(e.get("revoked") for e in s["events"]))
        self.assertEqual(s["claims"], [])
        self.assertNotIn("松针", str(self.packet()))
        self.assertFalse(inspect(self.packet()))

    def test_removing_then_resaving_does_not_expand_an_old_scope(self):
        self.new()
        self.store.forget(self.entry)
        self.store.remember(self.origin, "D1")
        self.assertNotEqual(self.store.memories()[0]["id"], self.entry)
        self.assertFalse(self.drain()["claims"])
        self.new()
        self.assertIn("松针", self.drain()["report"])

    def test_expired_after_job_creation(self):
        self.new(run=False)
        self.clock.now += MEMORY_TTL
        self.command("run")
        self.assertEqual(self.drain()["evidence"], [])

    def save_revisions(self):
        # Two independent snapshots may have the same URL and character offset.
        for days in (14, 45):
            self.clock.now += 1
            doc = {
                "title": "巡检规范",
                "text": f"巡检记录保存 {days} 天。",
                "url": "https://zh.wikipedia.org/?curid=42",
            }
            self.runner = Runner(self.store, search=lambda *_, doc=doc: [doc])
            job = self.create("巡检记录", source="wiki")
            self.assertEqual(self.drain()["status"], "waiting")
            self.command("approve")
            self.assertEqual(self.drain()["status"], "done")
            self.store.remember(job, "D1")
        latest, older = self.store.memories()[:2]
        self.create(
            "巡检记录", memory=True, source="notes", notes=[{"title": "无关", "text": "公告"}]
        )
        return latest, older

    def test_same_location_keeps_the_selected_bookmark(self):
        latest, _ = self.save_revisions()
        s = self.drain()
        self.assertEqual(len(s["evidence"]), 1)
        self.assertIn("45 天", s["report"])
        self.assertEqual(s["evidence"][0]["bookmark"]["id"], latest["id"])
        self.assertFalse(inspect(self.packet()))

    def test_revoked_revision_cannot_borrow_an_older_bookmark(self):
        latest, older = self.save_revisions()
        rank = agent.rank

        def delayed(docs, query):
            results = rank(docs, query)
            if results and results[0].get("bookmark", {}).get("id") == latest["id"]:
                self.store.forget(latest["id"])
            return results

        with patch("yanji.agent.rank", delayed):
            s = self.drain()
        self.assertEqual(s["status"], "done")
        self.assertTrue(any(e.get("revoked") for e in s["events"]))
        self.assertEqual(s["evidence"][0]["bookmark"]["id"], older["id"])
        self.assertIn("14 天", s["report"])
        self.assertNotIn("45 天", str(self.packet()))
        self.assertFalse(inspect(self.packet()))

    def test_committed_memory_has_auditable_provenance(self):
        self.new()
        s = self.drain()
        self.store.forget(self.entry)
        self.assertIn("松针", s["report"])
        packet = self.packet()
        self.assertFalse(inspect(packet))
        self.assertEqual(packet["evidence"][0]["bookmark"]["from_job"], self.origin)
        self.assertIn("收藏快照", report.markdown(packet))
        state = self.store.get(self.job, internal=True)
        self.assertEqual(state["memories"], [])
        state.update(model=True, phase="decide")
        ctx = json.loads(build_context(state)[0]["messages"][1]["content"])
        self.assertIn("已过时", ctx["evidence"][0]["origin"])
        packet["evidence"][0]["bookmark"]["ref"] = "wrong"
        self.assertIn("evidence", inspect(packet))

    def test_legacy_snapshot_cannot_revive_a_revoked_note(self):
        old = self.store.memories()[0]["doc"]
        self.new()
        with self.store.connection(write=True) as db:
            db.execute(
                "UPDATE runs SET data=json_set(data,'$.memories',json(?)) WHERE id=?",
                (json.dumps([old]), self.job),
            )
        self.store.forget(self.entry)
        self.assertFalse(self.drain()["evidence"])
        self.assertNotIn("松针", str(self.store.get(self.job, internal=True)))
