"""Logical deletion of a single terminal task, including late work and request retries."""

import sqlite3

from scripts.audit import inspect
from yanji.contracts import Study, fingerprint
from yanji.report import bundle
from yanji.store import Conflict, Store, event

from .base import Case


class Removal(Case):
    def private_task(self):
        spec = Study(
            topic="海风项目结项",
            source="notes",
            notes=[{"title": "结项记录", "text": "海风项目结项需要两名评审签字。"}],
        )
        self.job = self.store.create(spec, key="reused-after-restart", run=True)
        self.drain()
        self.store.remember(self.job, "D1")
        return self.job, spec

    def test_removal_revokes_future_recall_but_preserves_independent_snapshots(self):
        source, spec = self.private_task()
        second = self.create(spec.topic, memory=True)
        prior = self.drain()
        self.assertIn("两名评审", prior["report"])
        self.create(spec.topic, memory=True, run=False)
        self.assertEqual(self.store.remove(source, self.store.get(source)["version"]), 1)
        self.assertEqual(self.store.memories(), [])
        self.assertEqual(self.store.events(source, 0), [])
        self.assertEqual(self.store.get(second), prior)
        self.assertFalse(inspect(bundle(*self.store.snapshot(second))))
        self.command("run")
        after = self.drain()
        self.assertNotIn("两名评审", after["report"])
        self.assertFalse(any(e["origin"] == "memory" for e in after["evidence"]))

    def test_lost_response_and_removal_cannot_recreate_a_billed_job(self):
        key = "one-time-request"
        spec = Study(topic="检索", model=True)
        self.job = self.store.create(spec, "local/testing", key, run=True)
        s, token, _ = self.store.claim()
        self.assertTrue(self.store.reserve_model(self.job, token, 512))
        self.command("cancel")
        self.store.remove(self.job, self.store.get(self.job)["version"])
        db = Store(self.path, self.clock)
        self.assertFalse(db.renew(self.job, token))
        self.assertFalse(db.reserve_model(self.job, token, 1024))
        self.assertFalse(db.commit(s, token, event("decision", "late")))
        self.assertRaises(Conflict, db.create, spec, "local/testing", key, True)
        with db.connection() as conn:
            for table in ("runs", "trace", "reservations"):
                self.assertEqual(conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0], 0)
            self.assertEqual(
                conn.execute("SELECT * FROM retired_requests").fetchone()[0], fingerprint(key)
            )
        self.assertGreater(db.create(spec, "local/testing", "fresh"), self.job)

    def test_delete_rollback_restores_every_record(self):
        job, spec = self.private_task()
        snapshot = self.store.get(job)
        memories = self.store.memories()
        with self.store.connection(write=True) as db:
            db.execute("""CREATE TRIGGER interrupt_removal BEFORE DELETE ON runs
                          BEGIN SELECT RAISE(ABORT,'simulated failure'); END;""")
        self.assertRaises(sqlite3.IntegrityError, self.store.remove, job, snapshot["version"])
        self.assertEqual(self.store.get(job), snapshot)
        self.assertEqual(self.store.memories(), memories)
        with self.store.connection() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM retired_requests").fetchone()[0], 0)
        self.assertEqual(self.store.create(spec, key="reused-after-restart", run=True), job)
