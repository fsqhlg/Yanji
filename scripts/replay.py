"""Replay four archived Qwen runs against the current host. No ML weights or API needed."""

import argparse
import json
from pathlib import Path
from unittest.mock import patch

from scripts.audit import inspect
from scripts.trials import CHALLENGES, run, score
from yanji.context import build_context

RECORDS = Path(__file__).resolve().parents[1] / "reports" / "weak-before"


class Trace:
    """Only handles the archived read-only, single-search note fixtures."""

    def __init__(self, packet):
        if inspect(packet) or packet["source"] != "notes" or len(packet["queries"]) != 1:
            raise ValueError("Expected an intact single-search notes run")
        self.identity = "replay/" + packet["model"]
        self.decisions = [e for e in packet["events"] if e["kind"] == "decision"]
        self.query = packet["queries"][0]
        self.documents = {d["id"]: d for d in packet["candidates"]}
        self.index = 0

    def rank(self, docs, query):
        # Keep the original BGE order. Only inputs in the checked-in notes can be returned.
        if query != self.query["query"]:
            raise ValueError("Search terms changed")
        ordered = []
        for ref in self.query["ids"]:
            old = self.documents[ref]
            doc = next(
                (
                    d
                    for d in docs
                    if all(d[k] == old[k] for k in ("title", "text", "url", "offset"))
                ),
                None,
            )
            if not doc:
                raise ValueError("Source snapshot changed")
            ordered.append(doc)
        return ordered

    def call(self, state, metrics, *, reserve):
        event = self.decisions[self.index]
        if state["step"] != event["step"]:
            raise ValueError("Diverged from the archived decisions")
        self.index += 1
        metrics["replayed_seq"] = event["seq"]
        metrics["context"] = build_context(state)[1]
        # No reservation and no usage. This is a previous proposal, not a new provider call.
        return event["tool"], event["args"]


def replay(case, packet):
    if packet["topic"] != case["topic"] or packet["skill"] != case.get("skill", "brief"):
        raise ValueError("Fixture changed")
    trace = Trace(packet)
    with patch("yanji.agent.rank", trace.rank):
        row, current = run(case, trace, False)
    if (
        current["status"] != "done"
        or inspect(current)
        or current["usage"]["calls"]
        or current["evidence"] != packet["evidence"]
        or trace.index != len(trace.decisions)
    ):
        raise ValueError("Could not reproduce the complete evidence and decision sequence")
    guards = [e["guard"]["check"] for e in current["events"] if "guard" in e]
    return {
        "case": case["name"],
        "archive_checksum": packet["checksum"],
        "recorded_decisions": trace.index,
        "same_evidence": True,
        "before": packet["report"],
        "after": current["report"],
        "guards": guards,
        "passed": row["passed"],
        "prior_meets_current_contract": all(score(packet, case).values()),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    results = []
    for case in CHALLENGES:
        packet = json.loads((RECORDS / (case["name"] + ".json")).read_text("utf-8"))
        result = replay(case, packet)
        results.append(result)
        print("\n" + case["topic"])
        print("原始回答  " + result["before"].replace("\n\n", "  "))
        print("重放结果  " + result["after"].replace("\n\n", "  "))
        print("执行检查  " + (", ".join(result["guards"]) or "原样通过"))
    summary = {"mode": "archived decisions and search order", "model_calls": 0, "results": results}
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", "utf-8")
    if not all(r["passed"] for r in results):
        raise SystemExit(1)
    print("\n通过 4 / 4 · 使用原始检索顺序，证据片段完全一致。没有调用模型。")


if __name__ == "__main__":
    main()
