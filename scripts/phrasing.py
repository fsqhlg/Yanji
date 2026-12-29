"""Collect synthetic Qwen proposals for review inside scripts.offline. No production logging."""

import argparse
from pathlib import Path

from scripts import trials
from scripts.pairs import LOCAL
from yanji.contracts import decode_object, fingerprint, parse

FIXTURES = decode_object(Path(__file__).with_name("phrasing_cases.json").read_bytes())
PIN = "e1bab49323f29ba6a19dbf2986720fb789d10a371830067340ef8f5f25e4765f"
CASES = [
    {
        "name": p["name"],
        "topic": p["topic"],
        "notes": [{"title": "管理通知", "text": p["source"]}],
        "source": "notes",
        "checks": [],  # Existing runner only. Discard automatic scores, review the proposal.
    }
    for p in FIXTURES["local"]
]


class Recorder:
    identity = LOCAL.identity

    def __init__(self):
        self.submissions = []

    def call(self, state, metrics, *, reserve):
        name, args = LOCAL.call(state, metrics, reserve=reserve)
        if name == "finish":
            self.submissions.append(
                {
                    "event": state["version"] + 1,
                    "digest": metrics["context"]["evidence_digest"],
                    "args": args,
                }
            )
        return name, args


def validate(case, record):
    packet = record["packet"]
    proposals = record["submissions"]
    if (
        record["case"] != fingerprint(case)
        or record["receipt"] != fingerprint([record["case"], packet["checksum"], proposals])
        or packet["model"] != LOCAL.identity
        or packet["hybrid"] is not True
        or any(d["text"] != case["notes"][0]["text"] for d in packet["candidates"])
    ):
        raise ValueError("Unexpected local record")
    trials.result_for(case, packet)  # Includes complete evidence, context and event audit.
    seqs = set()
    for proposal in proposals:
        seq = proposal["event"]
        event = packet["events"][seq - 1]
        if (
            seq in seqs
            or seq != event["seq"]
            or event["context"]["evidence_digest"] != proposal["digest"]
            or "usage" not in event
            or (
                event.get("tool") == "finish"
                and event["args"] != parse("finish", proposal["args"], ["finish"])
            )
        ):
            raise ValueError("Proposal does not match the recorded decision")
        seqs.add(seq)
    for event in packet["events"]:
        if (
            event["kind"] == "decision"
            and (event["tool"] == "finish" or event.get("guard", {}).get("proposed") == "finish")
            and event["seq"] not in seqs
        ):
            raise ValueError("Missing finish proposal")


def collect(out, *, verify_only):
    if fingerprint(FIXTURES) != PIN:
        raise ValueError("Different review set")
    meta = {**trials.manifest(CASES, LOCAL, True), "fixture": PIN}
    path = out / "manifest.json"
    if path.exists():
        if decode_object(path.read_bytes()) != meta:
            raise ValueError("Different engine or review set")
    elif verify_only or any(out.iterdir()):
        raise ValueError("Missing manifest")
    else:
        trials.atomic_json(path, meta)
    for case in CASES:
        path = out / (case["name"] + ".json")
        if not path.exists() and not verify_only:
            model = Recorder()
            _, packet = trials.run(case, model, True)
            record = {
                "case": fingerprint(case),
                "packet": packet,
                "submissions": model.submissions,
                "receipt": fingerprint([fingerprint(case), packet["checksum"], model.submissions]),
            }
            trials.atomic_json(path, record)
        validate(case, decode_object(path.read_bytes()))
        print("verified", case["name"], flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--verify-only", action="store_true")
    options = parser.parse_args()
    if not options.verify_only:
        # Only the dedicated namespace launcher may start real collection.
        import socket

        from scripts.offline import check_routes

        check_routes(
            socket.if_nameindex(),
            Path("/proc/net/route").read_text(),
            Path("/proc/net/ipv6_route").read_text(),
        )
        if Path.cwd() != Path("/work") or options.output != Path("artifacts"):
            parser.error("Use scripts.offline for collection")
    collect(options.output, verify_only=options.verify_only)
