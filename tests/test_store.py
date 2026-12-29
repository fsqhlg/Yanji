import json
import sqlite3
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock

from yanji.contracts import Study
from yanji.runner import Runner
from yanji.store import LEASE, MEMORY_TTL, Conflict, Store, event

from .base import Case


class Reliability(Case):
    def test_reopen_process_at_every_boundary(self):
        job = self.create()
        expected = self.drain()
        child = """import os,sys
from yanji.store import Store
from yanji.runner import Runner
db=Store(sys.argv[1],lambda:1_800_000_000.)
r=Runner(db)
for _ in range(int(sys.argv[2])):
    r.cycle()
os._exit(17)"""
        for position in range(1, 2 * expected["step"] + 1):
            run = self.create()
            with self.subTest(position=position):
                process = subprocess.run(
                    [sys.executable, "-c", child, self.path, str(position)], timeout=12
                )
                self.assertEqual(process.returncode, 17)
                self.assertEqual(self.store.get(run)["version"], position + 1)
                actual = self.drain()
                self.assertEqual(actual["report"], expected["report"])
                self.assertEqual(actual["evidence"], expected["evidence"])
                self.assertEqual(len(actual["events"]), len(expected["events"]))
        self.assertNotEqual(job, run)

    def test_request_idempotency(self):
        def create(_):
            return self.store.create(Study(topic="断点续跑"), key="once", run=True)

        with ThreadPoolExecutor(6) as workers:
            ids = list(workers.map(create, range(12)))
        self.assertEqual(len(set(ids)), 1)
        with self.assertRaises(Conflict):
            self.store.create(Study(topic="另一个任务"), key="once", run=True)

    def test_runners_exclude_concurrent_calls(self):
        self.create()
        with ThreadPoolExecutor(6) as workers:
            claims = [c for c in workers.map(lambda _: self.store.claim(), range(12)) if c]
        self.assertEqual(len(claims), 1)
        s, token, attempt = claims[0]
        self.assertEqual(attempt, 1)
        self.clock.now += LEASE + 1
        new_state, new_token, new_attempt = self.store.claim()
        self.assertNotEqual(token, new_token)
        self.assertEqual(new_attempt, 2)
        self.assertFalse(self.store.commit(s, token, event("stale", "迟到的工作者")))
        self.assertTrue(self.store.commit(new_state, new_token, event("fresh", "当前工作者")))
        self.assertEqual(self.store.get(self.job)["events"][-1]["kind"], "fresh")

    def test_stale_completion_after_cancel(self):
        self.create()
        s, t, _ = self.store.claim()
        self.command("cancel")
        self.assertFalse(self.store.commit(s, t, event("late", "过期")))
        self.assertEqual(self.drain()["status"], "cancelled")

    def test_paused_step_and_stale_control(self):
        self.create(run=False)
        self.command("step")
        state = self.drain()
        self.assertEqual((state["status"], state["step"]), ("paused", 1))
        with self.assertRaises(Conflict):
            self.store.command(self.job, "step", 1)
        self.command("run")
        self.assertEqual(self.drain()["status"], "done")

    def test_pause_while_model_in_flight(self):
        self.create(model=True)
        started, proceed = threading.Event(), threading.Event()

        def call(s, metrics, *, reserve):
            started.set()
            if not proceed.wait(3):
                raise RuntimeError
            return "plan", {"questions": ["长任务"]}

        model = Mock()
        model.call = call
        self.runner = Runner(self.store, model)
        with ThreadPoolExecutor(1) as pool:
            result = pool.submit(self.runner.cycle)
            self.assertTrue(started.wait(3))
            self.command("pause")
            proceed.set()
            self.assertTrue(result.result())
        s = self.drain()
        self.assertEqual(s["status"], "paused")
        self.assertEqual(s["phase"], "act")
        self.assertEqual([e["seq"] for e in s["events"]], [1, 2, 3])
        self.command("step")
        self.assertEqual(self.drain()["plan"], ["长任务"])

    def test_dead_worker_retired(self):
        self.create()
        for _ in range(3):
            self.assertIsNotNone(self.store.claim())
            self.clock.now += LEASE + 1
        self.assertEqual(self.drain()["status"], "failed")
        self.command("run")
        self.assertEqual(self.drain()["status"], "done")

    def test_atomic_trace_rollback(self):
        self.create()
        with self.store.connection(write=True) as db:
            db.execute("""CREATE TRIGGER fail BEFORE INSERT ON trace
                BEGIN SELECT RAISE(ABORT,'fail'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            self.runner.cycle()
        s = self.store.get(self.job)
        self.assertEqual(len(s["events"]), 1)
        self.assertEqual(s["version"], 1)
        self.assertIsNone(s["pending"])

    def test_migrate_v1_without_destroying_original(self):
        with self.store.connection(write=True) as db:
            db.execute("PRAGMA user_version=0")
            db.execute("CREATE TABLE jobs(id INTEGER PRIMARY KEY,state TEXT)")
            for i, phase in enumerate(("done", "plan", "read"), 1):
                row = {
                    "phase": phase,
                    "step": 0 if phase == "plan" else 2,
                    "topic": "断点续跑",
                    "sources": [],
                    "queue": [],
                    "evidence": [],
                    "report": "保留文本",
                }
                db.execute("INSERT INTO jobs VALUES(?,?)", (i, json.dumps(row)))
        Store(self.path)
        migrated = Store(self.path)
        self.assertEqual(migrated.get(1)["report"], "保留文本")
        self.assertEqual(migrated.get(2)["status"], "paused")
        self.assertEqual(migrated.get(3)["status"], "paused")
        with migrated.connection() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM jobs").fetchone()[0], 3)

    def test_memory_is_opt_in_and_expires(self):
        original = self.create()
        self.drain()
        self.store.remember(original, "D1")
        self.store.remember(original, "D1")
        self.assertEqual(len(self.store.memories()), 1)
        self.create()
        self.assertNotIn("recall", [o["tool"] for o in self.drain()["observations"]])
        self.create(memory=True)
        self.assertEqual(self.drain()["evidence"][0]["origin"], "memory")
        self.clock.now += MEMORY_TTL
        self.assertEqual(self.store.memories(), [])
        self.create(memory=True)
        self.assertEqual(self.drain()["evidence"][0]["origin"], "library")
