"""Reproduce provider-wide cooldown races using separate SQLite connections."""

from unittest.mock import Mock, patch

from yanji.contracts import Transient
from yanji.runner import Runner
from yanji.store import Store

from .base import Case


class SearchAdmission(Case):
    def setUp(self):
        super().setUp()
        self.provider = Mock(return_value=[])
        self.runner = Runner(self.store, search=self.provider)
        self.peer = Store(self.path, self.clock)
        self.prepare()

    def prepare(self):
        self.create("agent memory", source="arxiv")
        self.assertEqual(self.drain()["status"], "waiting")
        self.command("approve")

    def test_deleted_search_still_throttles_next_task(self):
        def late(*args):
            self.command("cancel")
            self.peer.remove(self.job, self.peer.get(self.job)["version"])
            raise Transient("late", 40)

        self.provider.side_effect = late
        self.runner.cycle()
        self.provider.side_effect = None
        self.clock.now += 5
        self.prepare()
        self.runner.cycle()
        self.assertEqual(self.provider.call_count, 1)
        self.assertEqual(self.store.get(self.job)["due"], self.clock() + 35)

    def test_throttle_after_claim_refunds_attempt_and_preserves_pause(self):
        claim = self.store.claim()
        self.command("pause")
        with self.peer.connection(write=True) as db:
            db.execute("INSERT OR REPLACE INTO limits VALUES(?,?)", ("arxiv", self.clock() + 33))
        with patch.object(self.store, "claim", return_value=claim):
            self.runner.cycle()
        self.provider.assert_not_called()
        state = self.store.get(self.job)
        self.assertEqual((state["status"], state["due"]), ("paused", self.clock() + 33))
        with self.peer.connection() as db:
            self.assertEqual(
                db.execute("SELECT attempts FROM runs WHERE id=?", (self.job,)).fetchone()[0], 0
            )
        self.command("run")
        self.clock.now += 33
        self.runner.cycle()
        self.provider.assert_called_once()
