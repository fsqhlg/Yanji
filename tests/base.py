import tempfile
import unittest

from yanji.contracts import Study
from yanji.runner import Runner
from yanji.store import Store


class Clock:
    def __init__(self):
        self.now = 1_800_000_000.0

    def __call__(self):
        return self.now


class Case(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = directory.name + "/test.db"
        self.clock = Clock()
        self.store = Store(self.path, self.clock)
        self.runner = Runner(self.store)

    def create(self, topic="长任务中断后怎样恢复？", run=True, **options):
        self.job = self.store.create(Study(topic=topic, **options), run=run)
        return self.job

    def command(self, action):
        s = self.store.get(self.job)
        p = s["pending"] or {}
        self.store.command(self.job, action, s["version"], p.get("challenge"))

    def drain(self):
        for _ in range(50):
            if not self.runner.cycle():
                return self.store.get(self.job)
        self.fail("任务未在预算内结束")
