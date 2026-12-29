"""Run python -m tests.test_phrasing for the full fixed HTTP control matrix."""

import json
import unittest

import httpx

from scripts.audit import inspect
from scripts.phrasing import FIXTURES, PIN
from scripts.service import isolated_service
from yanji.contracts import fingerprint
from yanji.grounding import concern

from .test_qualifiers import provider, respond


def rows():
    for group in FIXTURES["controls"]:
        for kind in ("supported", "unsafe"):
            for i, text in enumerate(group[kind], 1):
                yield f"{group['name']}/{kind}/{i}", group, text


def exercise():
    captured = []

    def reply(request):
        return respond(request, probe, "proposal", captured)

    model = provider(reply)
    results = {}
    with (
        isolated_service(model=model) as origin,
        httpx.Client(base_url=origin, trust_env=False, timeout=20) as client,
    ):
        for key, group, text in rows():
            captured.clear()
            probe = {"field": group["field"], "proposal": text}
            payload = {
                "topic": group["topic"],
                "source": "notes",
                "model": True,
                "expected_model": model.identity,
                "notes": [{"title": "管理通知", "text": group["source"]}],
            }
            job = client.post("/jobs?run=true", json=payload).raise_for_status().json()
            path = "/jobs/" + str(job["id"])
            stream = client.get(path + "/events").raise_for_status().text
            packet = client.get(path + "/export/json").raise_for_status().json()
            seq = [int(line[4:]) for line in stream.splitlines() if line.startswith("id: ")]
            assert seq == list(range(1, 10)) and not inspect(packet), key
            assert len(captured) == packet["usage"]["calls"] == 4
            assert captured[-1] == [{"id": "D1", "text": group["source"]}]
            decision = packet["events"][-2]
            if decision["tool"] == "finish":
                assert packet["claims"] == [{"text": text, "refs": ["D1"]}]
                results[key] = "accepted"
            else:
                assert decision["tool"] == "abstain" and not packet["claims"]
                assert decision["guard"]["proposed"] == "finish"
                results[key] = decision["guard"]["check"]
    return results


class Phrasing(unittest.TestCase):
    def test_controls(self):
        self.assertEqual(fingerprint(FIXTURES), PIN)
        supported = set()
        for key, group, text in rows():
            with self.subTest(key=key):
                issue = concern(
                    group["topic"],
                    [{"id": "D1", "url": "doc", "text": group["source"]}],
                    [{"text": text, "refs": ["D1"]}],
                )
                if "/unsafe/" in key:
                    self.assertIsNotNone(issue)
                elif issue is None:
                    supported.add(key)
        prior = {p["name"] + "/supported/1" for p in FIXTURES["controls"]}
        self.assertTrue(prior <= supported)
        self.assertGreaterEqual(len(supported), 14)

    def test_aliases_cannot_hide_subjects_or_qualifiers(self):
        def risk(topic, source, text):
            return concern(
                topic,
                [{"id": "D1", "url": "doc", "text": source}],
                [{"text": text, "refs": ["D1"]}],
            )

        self.assertIsNotNone(
            risk(
                "会员的托运限额是多少？", "非会员的托运限额为 8 公斤。", "会员的托运限额为 8 千克。"
            )
        )
        self.assertIsNotNone(
            risk(
                "园区的配给上限是多少？",
                "每人的配给上限为 6 升。仅适用于职工。",
                "配给上限为 6 升，只适用于职工。",
            )
        )
        q = "测试站的托运限额是多少？"
        doc = "测试站的托运限额为 8 千克/人。仅适用于正式会员。"
        ok = "托运限额为每人 8 公斤，只适用于正式会员。"
        self.assertIsNone(risk(q, doc, ok))
        for edit in (
            ("正式会员", "非正式会员"),
            ("每人", "每次"),
            ("为", "不是"),
            ("只适用于", "不只适用于"),
        ):
            self.assertIsNotNone(risk(q, doc, ok.replace(*edit)))
        self.assertIsNotNone(risk(q, doc, ok + "其他人也可参加。"))
        version = "旧版已废止，限重为 20 千克。现行版规定限重为 8 千克。"
        q = "按当前规定，器材的限重是多少？"
        self.assertIsNone(risk(q, version, "按当前有效版本，限重为 8 公斤。"))
        self.assertIsNotNone(risk(q, version, "按当前有效版本，限重为 20 公斤。"))
        self.assertIsNotNone(risk(q, version, "现行版另有说明，限重为 20 千克。"))


if __name__ == "__main__":
    print(json.dumps(exercise(), indent=2))
