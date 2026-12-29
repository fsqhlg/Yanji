"""Independent synthetic checks for field scope at clause and window boundaries."""

import json
import unittest

import httpx

from scripts.audit import inspect
from scripts.service import isolated_service
from yanji.contracts import fingerprint
from yanji.grounding import concern

from .test_qualifiers import provider, respond

QUESTION = "按北厅说明，持卡人的携带限额是多少？"
FACT = "携带限额为 8 公斤"
ALIAS = "携带限额为 8 千克。"
EXCLUSION = "不适用于持卡人"
TAIL = "持卡人的" + FACT + "。" + "须知" * 123 + "北厅说明。" + "请查阅" * 30
# The same visible read starting at 113 can follow either a negation or a full stop.
CUT = "公告" * 55 + "见，非" + TAIL
WHOLE = "公告" * 56 + "。" + TAIL
INLINE = EXCLUSION + "，" + FACT + "。"
CASES = {
    "cut_alias": (CUT, ALIAS, False),
    "cut_literal": (CUT, FACT + "。", False),
    "inline_alias": (INLINE, ALIAS, False),
    "inline_literal": (INLINE, FACT + "。", False),
    "full_negation": ("非持卡人的" + FACT + "。", FACT + "。", False),
    "trailing": (FACT + "，" + EXCLUSION + "。", FACT + "。", False),
    "intact_alias": (WHOLE, ALIAS, True),
    "intact_literal": (WHOLE, FACT + "。", True),
    "preserved": (INLINE, INLINE, True),
    "preserved_alias": (INLINE, EXCLUSION + "，" + ALIAS, True),
}


def exercise():
    captured = []
    model = provider(lambda request: respond(request, probe, "proposal", captured))
    results = {}
    with (
        isolated_service(model=model) as origin,
        httpx.Client(base_url=origin, trust_env=False, timeout=20) as client,
    ):
        for key, (source, proposal, _) in CASES.items():
            captured.clear()
            probe = {"field": "携带限额", "proposal": proposal}
            payload = {
                "topic": QUESTION,
                "source": "notes",
                "model": True,
                "expected_model": model.identity,
                "notes": [{"title": "说明", "text": source}],
            }
            job = client.post("/jobs?run=true", json=payload).raise_for_status().json()
            path = "/jobs/" + str(job["id"])
            stream = client.get(path + "/events").raise_for_status().text
            packet = client.get(path + "/export/json").raise_for_status().json()
            seq = [int(line[4:]) for line in stream.splitlines() if line.startswith("id: ")]
            assert seq == list(range(1, 10)) and not inspect(packet), key
            assert len(captured) == packet["usage"]["calls"] == 4
            decision = packet["events"][-2]
            doc = packet["evidence"][0]
            lo, hi = decision["context"]["spans"]["D1"]
            start, end = doc["start"] + lo, doc["start"] + hi
            visible = source[start:end]
            assert captured[-1] == [{"id": "D1", "text": visible}]
            if decision["tool"] == "finish":
                assert packet["claims"] == [{"text": proposal, "refs": ["D1"]}]
                outcome = "accepted"
            else:
                assert decision["tool"] == "abstain" and not packet["claims"]
                assert decision["guard"]["proposed"] == "finish"
                outcome = decision["guard"]["check"]
            results[key] = [outcome, start, end, fingerprint(visible)]
    return results


class ScopeEdges(unittest.TestCase):
    def test_http_scope(self):
        results = exercise()
        for key, (_, _, accept) in CASES.items():
            with self.subTest(case=key):
                self.assertEqual(results[key][0] == "accepted", accept)
        self.assertEqual(results["cut_alias"][1:], results["intact_alias"][1:])

    def test_distinguish_field_names_and_explicit_owners(self):
        def check(source, text, question=QUESTION, start=0):
            doc = {"id": "D1", "url": "doc", "text": source}
            return concern(
                question,
                [doc],
                [{"text": text, "refs": ["D1"]}],
                visible={"D1": [start, len(source)]},
                candidates=[doc],
            )

        clause = "持卡人，" + FACT + "。"
        self.assertIsNotNone(check("非" + clause, "持卡人，" + ALIAS, start=1))
        full = "持卡人的" + FACT + "。"
        both = full + "非" + full
        self.assertIsNone(check(both, ALIAS))
        self.assertIsNone(check("非" + full[:-1] + "，" + full, FACT + "。"))
        self.assertIsNotNone(check(full[:-1].replace("8", "5") + "，非" + full, FACT + "。"))
        self.assertIsNotNone(check("仅适用于年龄为 18 岁的学员，" + FACT + "。", FACT + "。"))
        self.assertIsNotNone(check(full, FACT + "。", QUESTION.replace("持卡", "非持卡")))
        self.assertIsNotNone(check(full.replace("公斤", "克") + "非" + full, FACT + "。"))
        many = "仅适用于成人，" + INLINE
        self.assertIsNone(check(many, many))
        self.assertIsNotNone(check(many, INLINE))
        self.assertIsNone(
            check(
                "不含税单价为 20 元，含税单价为 23 元。",
                "含税单价为 23 元。",
                "账单的含税单价是多少？",
            )
        )
        self.assertIsNotNone(check(INLINE, EXCLUSION + "，" + ALIAS, start=len(EXCLUSION) + 1))
        self.assertIsNotNone(check(FACT + "，" + EXCLUSION + "。", FACT + "。", start=0))

    def test_compression(self):
        doc = {"id": "D1", "url": "doc", "text": "非持卡人的" + FACT + "。"}
        for text in (ALIAS, FACT + "。"):
            issue = concern(
                QUESTION,
                [doc],
                [{"text": text, "refs": ["D1"]}],
                visible={"D1": [1, len(doc["text"])]},
                candidates=[doc],
            )
            self.assertIsNotNone(issue)


if __name__ == "__main__":
    print(json.dumps(exercise(), indent=2))
