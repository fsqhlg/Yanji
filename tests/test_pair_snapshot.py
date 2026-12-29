"""Synthetic packets only. Never start a model, a worker or a network request."""

import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import pair_snapshot as snap
from scripts import pairs, trials
from tests.test_pairs import article
from yanji.contracts import fingerprint
from yanji.report import verify


class PairSnapshot(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.out = Path(temp.name)
        self.root = self.out / "run"
        self.root.mkdir()
        self.path = self.out / snap.FILENAME
        self.data = self.out / "fake.json"
        blob = json.dumps({"data": [article(i) for i in range(6)]}).encode()
        self.data.write_bytes(blob)
        self.enterContext(patch.object(pairs, "DATA_SHA", hashlib.sha256(blob).hexdigest()))
        self.cases = pairs.select(blob, "holdout")
        self.meta = trials.manifest(self.cases, pairs.LOCAL, True)
        self.enterContext(patch.object(snap, "MANIFEST", fingerprint(self.meta)))
        sha = hashlib.sha256(Path(pairs.__file__).read_bytes()).hexdigest()
        self.enterContext(patch.object(snap, "SCRIPT", sha))
        self.enterContext(patch.object(trials, "run", side_effect=AssertionError("inference")))
        trials.atomic_json(self.root / "manifest.json", self.meta)

    def packet(self, i, status="failed"):
        case = self.cases[i]
        packet = {
            "format": "yanji.research/2",
            "model": pairs.LOCAL.identity,
            "hybrid": True,
            "topic": case["topic"],
            "source": "notes",
            "skill": "brief",
            "created": 0,
            "version": 2,
            "status": status,
            "end_reason": "",
            "claims": [],
            "candidates": [],
            "evidence": [],
            "plan": [],
            "queries": [],
            "report": "PRIVATE",
            "reviews": {},
            "usage": dict.fromkeys(snap.USAGE, 0),
            "events": [
                {"kind": "create", "seq": 1, "detail": "PRIVATE"},
                {"kind": "failure", "seq": 2, "at": 1, "step": 0, "status": status},
            ],
        }
        packet["verification"] = verify(packet)
        packet["checksum"] = fingerprint(packet)
        path = self.root / (case["name"] + ".json")
        trials.atomic_json(path, packet)
        return path

    def save(self):
        return snap.snapshot(self.data, self.root, self.out)

    def test_complete_pairs_only_keep_failures_and_reject_gaps(self):
        self.packet(0)
        self.assertEqual(self.save(), 0)
        self.assertFalse(self.path.exists())
        self.packet(1)
        self.packet(2)
        self.assertEqual(self.save(), 1)
        original = self.path.read_bytes()
        self.assertNotIn(b"PRIVATE", original)
        self.assertNotIn(self.cases[0]["topic"].encode(), original)
        self.assertEqual(snap.load(self.path)["rows"][0]["full"], "failed")
        self.packet(4)
        self.assertRaisesRegex(ValueError, "Gap", self.save)
        self.assertEqual(self.path.read_bytes(), original)

    def test_reaudit_and_never_shrink_or_replace_rows(self):
        first = self.packet(0)
        second = self.packet(1)
        self.save()
        original = self.path.read_bytes()
        trials.atomic_json(first, {**snap.load(first), "checksum": "bad"})
        self.assertRaisesRegex(ValueError, "inconsistent", self.save)
        self.packet(0, "done")
        self.assertRaisesRegex(ValueError, "Previous rows", self.save)
        second.unlink()
        self.assertRaisesRegex(ValueError, "Previous rows", self.save)
        self.assertEqual(self.path.read_bytes(), original)

    def test_exact_suffix_only_and_reject_leaking_extra_fields(self):
        self.packet(0)
        self.packet(1)
        self.save()
        self.root = self.out / "suffix"
        self.root.mkdir()
        self.assertEqual(snap.suffix_cases(self.data, self.root, self.out), self.cases[2:])
        for start in (4, 2):
            meta = trials.manifest(self.cases[start:], pairs.LOCAL, True)
            trials.atomic_json(self.root / "manifest.json", meta)
            if start == 4:
                self.assertRaisesRegex(ValueError, "Missing preceding", self.save)
        self.packet(2)
        self.packet(3)
        self.assertEqual(self.save(), 2)
        self.assertEqual(snap.suffix_cases(self.data, self.root, self.out), self.cases[2:])
        self.assertEqual(snap.suffix_cases(self.data, self.out / "new", self.out), self.cases[4:])
        saved = snap.load(self.path)
        saved["rows"][0]["text"] = "PRIVATE"
        saved["rows_sha256"] = fingerprint(saved["rows"])
        trials.atomic_json(self.path, saved)
        self.assertRaisesRegex(ValueError, "Unexpected row", self.save)

    def test_pinned_script_engine_data_and_manifest(self):
        for key in ("SCRIPT", "MANIFEST"):
            with patch.object(snap, key, "other"):
                self.assertRaises(ValueError, self.save)
        trials.atomic_json(self.root / "manifest.json", {**self.meta, "hybrid": False})
        self.assertRaisesRegex(ValueError, "manifest", self.save)
        self.data.write_bytes(b"wrong")
        self.assertRaisesRegex(ValueError, "XQuAD", self.save)
        self.assertFalse(self.path.exists())
