import copy
import json
from pathlib import Path

from yanji.changes import compare
from yanji.report import bundle
from yanji.store import Conflict

from .base import Case


class ChangeSet(Case):
    def snapshot(self, text, topic="录音保留多久？", title="资料"):
        self.create(topic, source="notes", notes=[{"title": title, "text": text}])
        self.drain()
        return self.store.get(self.job, internal=True)

    def test_same_ref_and_title_do_not_bind_distinct_content(self):
        old = self.snapshot("录音保留 14 天。")
        new = self.snapshot("录音保留 45 天。")
        self.assertEqual(old["claims"][0]["refs"], new["claims"][0]["refs"])
        self.assertEqual(compare(old, new)["common_evidence"], 0)
        new["claims"][0]["text"] = old["claims"][0]["text"]
        result = compare(old, new)
        self.assertEqual(result["relinked"], 1)
        self.assertEqual(result["same"], 0)
        self.assertEqual(result["after"]["claims"][0]["change"], "relinked")
        self.assertNotIn("change", old["claims"][0])

    def test_text_edits_preserve_unicode_and_complete_numbers(self):
        old = self.snapshot("📅 录音保留 14.5 天。")
        new = self.snapshot("📅 录音保留 45 天。")
        result = compare(old, new)
        for side, expected in (("before", "14.5"), ("after", "45")):
            claim = result[side]["claims"][0]
            self.assertEqual("".join(t for t, _ in claim["segments"]), claim["text"])
            self.assertEqual([t for t, changed in claim["segments"] if changed], [expected])

    def test_ref_number_order_and_review_do_not_change_the_evidence(self):
        self.create()
        self.drain()
        old = bundle(*self.store.snapshot(self.job))
        new = copy.deepcopy(old)
        self.assertGreater(len(old["claims"]), 1)
        for entry in new["evidence"] + new["candidates"]:
            entry["id"] = "D1" + entry["id"][1:]
        for claim in new["claims"]:
            claim["refs"] = ["D1" + ref[1:] for ref in claim["refs"]]
        new["claims"].reverse()
        new["reviews"] = {"0": "supported"}
        change = compare(old, new)
        self.assertEqual(change["same"], len(old["claims"]))
        self.assertEqual(change["common_evidence"], len(new["evidence"]))
        self.assertEqual(change["relinked"], 0)
        self.assertNotIn("reviews", change["after"])

    def test_duplicate_text_matches_exact_support_first(self):
        self.create()
        self.drain()
        first = self.store.get(self.job, internal=True)
        first["claims"] = [
            {"text": "相同的表述", "refs": [doc["id"]]} for doc in first["evidence"][:2]
        ]
        second = copy.deepcopy(first)
        second["claims"].pop(0)
        result = compare(first, second)
        self.assertEqual(result["same"], 1)
        self.assertEqual(result["relinked"], 0)
        self.assertEqual(result["before"]["claims"][0]["change"], "only")

    def test_changed_window_is_a_different_basis(self):
        old = self.snapshot("录音保留 14 天。附注。")
        new = copy.deepcopy(old)
        e = new["evidence"][0]
        e.update(end=e["end"] - 1, text=e["text"][:-1])
        self.assertEqual(compare(old, new)["relinked"], 1)
        e.update(text="与原文不一致")
        self.assertRaises(Conflict, compare, old, new)

    def test_declined_result_has_no_claims_and_exposes_no_unread_text(self):
        root = Path(__file__).parents[1] / "reports"
        full, guarded = [
            json.loads((root / name / "absent.json").read_bytes())
            for name in ("weak-before", "weak-guarded")
        ]
        result = compare(full, guarded)
        self.assertEqual(result["before"]["claims"][0]["change"], "only")
        self.assertEqual(result["after"]["claims"], [])
        self.assertEqual(result["common_evidence"], 1)
        for key in ("events", "queries", "candidates", "plan"):
            self.assertNotIn(key, result["after"])

    def test_incompatible_or_unfinished_jobs_are_rejected(self):
        old = self.snapshot("录音保留 14 天。")
        for update in ({"topic": "其他问题"}, {"source": "wiki"}, {"status": "paused"}):
            self.assertRaises(Conflict, compare, old, {**old, **update})
