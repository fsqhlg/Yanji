"""Rebuild a report's references and tool receipt trail without a model, network or DB.

Integrity checks find accidental changes and missing records. They are not signatures.
"""

import argparse
import json
from pathlib import Path

from yanji.agent import INSUFFICIENT, abstention_report, quantities, render
from yanji.changes import compare
from yanji.contracts import (
    CONTEXT_BYTES,
    MAX_TOKENS,
    TOOLS,
    decode_object,
    fingerprint,
    request_estimate,
    token_total,
)
from yanji.grounding import check_claims
from yanji.report import VERDICTS, review_hint, source_coverage, verify
from yanji.store import Conflict
from yanji.windows import matches_request, visible_evidence


def history(packet):
    """Reconstruct the public state from receipts, independently of the snapshot hash."""
    events = packet["events"]
    if not events or events[0]["kind"] != "create":
        return {"creation"}
    if events[0]["detail"] == "导入旧版快照":
        return set()  # The old format did not record its individual decisions.
    issues = set()
    step = 0
    queries = iter(packet["queries"])
    discovered = {}
    docs = {doc["id"]: doc for doc in packet["candidates"]}
    if len(docs) != len(packet["candidates"]) or set(docs) != {e["id"] for e in packet["evidence"]}:
        issues.add("documents")
    plan = []
    approval = None
    finished = False
    for e in events[1:]:
        kind = e["kind"]
        denied = kind == "control" and e["command"] == "deny"
        if kind in ("tool", "rejected") or denied:
            step += 1
        if e["step"] != step:
            issues.add("steps")
        if kind == "approval":
            approval = e
        if kind != "tool" and not denied:
            continue
        call = approval if denied else e
        approval = None
        if not call or call["tool"] not in TOOLS:
            issues.add("action")
            continue
        name, args = call["tool"], call["args"]
        if name == "plan":
            if plan:
                issues.add("plan")
            plan = args["questions"]
        elif not plan:
            issues.add("plan")
        if name in ("search", "recall"):
            record = next(queries, None)
            if (
                not record
                or record["tool"] != name
                or record["query"] != args["query"]
                or record.get("denied", False) != denied
                or (denied and record["ids"])
            ):
                issues.add("queries")
                continue
            for ref in record["ids"]:
                if ref != f"D{len(discovered) + 1}":
                    issues.add("discovery")
                discovered[ref] = "memory" if name == "recall" else packet["source"]
        if name == "read":
            ref = args["id"]
            if ref not in discovered or ref not in docs or docs[ref]["origin"] != discovered[ref]:
                issues.add("discovery")
        if name == "finish":
            finished = True
    if next(queries, None) is not None:
        issues.add("queries")
    if plan != packet["plan"]:
        issues.add("plan")
    if len(events) > 1 and events[-1]["status"] != packet["status"]:
        issues.add("status")
    if packet["end_reason"] == "模型归纳":
        if not finished:
            issues.add("finish")
    elif packet["claims"] and packet["claims"] != [
        {"text": e["text"], "refs": [e["id"]]} for e in packet["evidence"]
    ]:
        issues.add("excerpts")
    return issues


def valid_meter(event, reservation):
    """A provider receipt replaces the estimate or explains a larger conservative charge."""
    charge = event["usage"]
    parts = event.get("reported_parts")
    total = event.get("reported_total")
    if "reported_minimum" in event:
        lower = event["reported_minimum"]
        if type(lower) is not int or not 0 < lower < 10**7 or "reported_parts" in event:
            return False
        if type(total) is int and total < lower and event["kind"] != "failure":
            return False
        reservation = max(reservation, lower)
    if "reported_parts" in event and (
        event["kind"] != "failure"
        or type(parts) is not int
        or not 0 <= parts < 2 * 10**7
        or parts == total
        or total is None
    ):
        return False
    if "reported_total" in event:
        if type(total) is not int or not 0 <= total < 2 * 10**7:
            return False
        reservation = max(reservation, total, parts or 0)
    elif "reported_minimum" not in event and not charge.get("estimated"):
        return bool(charge.get("input") or charge.get("output"))
    return (
        charge.get("estimated") == reservation
        and not charge.get("input")
        and not charge.get("output")
    )


def _rejected_at_execution(events, index):
    """A restored finish may be vetoed before it ever becomes a finding."""
    decision = events[index]
    digest = decision["context"].get("evidence_digest")
    for i in range(index + 1, len(events)):
        event = events[i]
        if event["kind"] == "expired" or (
            event["kind"] == "control" and event.get("command") in ("pause", "run", "step")
        ):
            if event["step"] != decision["step"] or any(
                key in event for key in ("usage", "tool", "context", "binding", "unconfirmed")
            ):
                return False
            continue
        # A model rejection in the next decision is not proof of this veto.
        return (
            event["kind"] == "rejected"
            and event.get("phase") == "act"
            and event["step"] == decision["step"] + 1
            and "usage" not in event
            and digest is not None
            and event.get("evidence_digest") == digest
        )
    return False


def inspect(packet):
    problems = []
    if packet["format"] != "yanji.research/2":
        return ["format"]
    if packet.get("checksum") != fingerprint({k: v for k, v in packet.items() if k != "checksum"}):
        problems.append("checksum")
    actual = verify(packet)
    if actual != packet["verification"] or not all(actual["spans"].values()):
        problems.append("evidence")
    if packet["claims"] and not actual["intact"]:
        problems.append("citations")
    if packet.get("skill") == "compare":
        guide = packet.get("guide")
        target = guide.get("min_sources") if isinstance(guide, dict) else None
        if type(target) is not int or target < 2:
            problems.append("source-coverage")
        else:
            actual_sources = source_coverage(packet)
            if (packet["claims"] and actual_sources["cited"] < target) or (
                "source_coverage" in packet and packet["source_coverage"] != actual_sources
            ):
                problems.append("source-coverage")
    elif "source_coverage" in packet:
        problems.append("source-coverage")
    if "review_hint" in packet and packet["review_hint"] != review_hint(packet):
        problems.append("review-hint")
    if (
        packet["claims"]
        and packet["end_reason"] != "旧版报告"
        and packet["report"] != render(packet["claims"])
    ):
        problems.append("render")
    events = packet["events"]
    problems.extend(history(packet))
    budget = packet.get("token_budget", MAX_TOKENS)
    initial_budget = events[0].get("token_budget", MAX_TOKENS) if events else MAX_TOKENS
    if (
        type(budget) is not int
        or not 1 <= budget <= MAX_TOKENS
        or (budget != MAX_TOKENS and packet["model"] == "offline")
        or initial_budget != budget
        or type(initial_budget) is not int
    ):
        problems.append("budget")
        budget = MAX_TOKENS
    if len(events) != packet["version"] or any(e["seq"] != i for i, e in enumerate(events, 1)):
        problems.append("sequence")
    totals = {k: 0 for k in ("calls", "input", "output", "estimated")}
    intent = grant = intent_guard = intent_digest = None
    reviews = {}
    reads = []
    stopped = False
    evidence = {e["id"]: e["text"] for e in packet["evidence"]}
    for index, e in enumerate(events):
        prior = token_total(totals)
        if "usage" in e and (e["usage"].keys() != totals.keys() or e["usage"].get("calls") != 1):
            problems.append("usage")
        for key, value in e.get("usage", {}).items():
            if key not in totals or type(value) is not int or value < 0:
                problems.append("usage")
                continue
            totals[key] += value
        kind = e["kind"]
        # Recovery can only settle a pre-dispatch reservation. There is no
        # provider receipt here that could legitimately exceed the ceiling.
        if "unconfirmed" in e or (kind in ("expired", "control") and "usage" in e):
            lost = e.get("usage", {})
            if (
                e.get("unconfirmed") is not True
                or kind not in ("expired", "control")
                or "context" in e
                or lost.get("input") != 0
                or lost.get("output") != 0
                or type(lost.get("estimated")) is not int
                or lost["estimated"] <= 0
            ):
                problems.append("usage")
            elif prior + lost["estimated"] > budget:
                problems.append("budget")
        if guard := e.get("guard"):
            if (
                kind != "decision"
                or guard.get("proposed") != "finish"
                or guard.get("detail") != e["detail"]
                or not guard["refs"]
                or not set(guard["refs"]) <= set(reads)
                or e["tool"] not in ("abstain", "read")
                or (e["tool"] == "abstain" and e["args"]["reason"] != guard["reason"])
            ):
                problems.append("guard")
        ctx = e.get("context", {})
        if "required_tokens" in e and (
            kind != "limit"
            or "usage" in e
            or type(e["required_tokens"]) is not int
            or "spans" not in ctx
            or type(ctx.get("bytes")) is not int
            or e["required_tokens"] != request_estimate(ctx["bytes"])
            or prior + e["required_tokens"] <= budget
        ):
            problems.append("budget")
        if any(k in e for k in ("reported_parts", "reported_minimum", "reported_total")) and (
            "usage" not in e or "spans" not in ctx
        ):
            problems.append("usage")
        if "evidence_digest" in ctx and not matches_request(ctx, packet["evidence"][: len(reads)]):
            problems.append("visible-digest")
        # Real provider decisions have a charge, even when only the estimate survived.
        # A replay has its own model identity. Renewals and local repairs lack context.
        if (
            "context" in e
            and kind in ("decision", "approval")
            and packet["model"].startswith(("local/", "openai/"))
            and "usage" not in e
        ):
            problems.append("usage")
        if "spans" in ctx:
            if set(ctx["spans"]) != set(reads) or any(
                ref not in evidence or not 0 <= lo < hi <= len(evidence[ref])
                for ref, (lo, hi) in ctx["spans"].items()
            ):
                problems.append("visible-spans")
            if kind in ("decision", "approval") and e["tool"] not in ctx["tools"]:
                problems.append("unavailable-tool")
            if (
                type(ctx.get("bytes")) is not int
                or type(ctx.get("before_bytes")) is not int
                or not 0 < ctx["bytes"] <= min(CONTEXT_BYTES, ctx["before_bytes"])
            ):
                problems.append("context-bytes")
            elif "usage" in e:
                estimate = request_estimate(ctx["bytes"])
                if prior + estimate > budget:
                    problems.append("budget")
                if not valid_meter(e, estimate):
                    problems.append("usage")
                if kind in ("approval", "decision") and token_total(totals) > budget:
                    problems.append("budget")
            if kind == "decision" and e["tool"] == "finish":
                read_docs = packet["evidence"][: len(reads)]
                if (
                    "evidence_digest" in ctx
                    and matches_request(ctx, read_docs)
                    and check_claims(
                        packet["source"],
                        packet["topic"],
                        read_docs,
                        e["args"]["claims"],
                        visible=ctx["spans"],
                        candidates=packet["candidates"],
                    )
                    and not _rejected_at_execution(events, index)
                ):
                    problems.append("visible-qualifiers")
                visible = {
                    doc["id"]: quantities(doc["text"])
                    for doc in visible_evidence(
                        packet["evidence"], ctx["spans"], packet["candidates"]
                    )
                }
                for claim in e["args"]["claims"]:
                    values = set().union(*(visible.get(ref, set()) for ref in claim["refs"]))
                    if not quantities(claim["text"]) <= values:
                        problems.append("visible-quantities")
        if kind in ("decision", "approval", "tool"):
            step = e["step"] - int(kind == "tool")
            binding = fingerprint([packet["id"], step, packet["source"], e["tool"], e["args"]])
            if e.get("binding") != binding:
                problems.append("binding")
            if kind != "tool":
                intent = binding
                intent_guard = e.get("guard")
                intent_digest = ctx.get("evidence_digest")
                grant = None
            else:
                if intent != binding:
                    problems.append("tool-without-intent")
                if (
                    e["tool"] == "search"
                    and packet["source"] in ("arxiv", "wiki")
                    and grant != binding
                ):
                    problems.append("tool-without-approval")
                if e["tool"] == "read":
                    reads.append(e["args"]["id"])
                if e["tool"] == "finish" and e["args"]["claims"] != packet["claims"]:
                    problems.append("finish")
                if e["tool"] == "finish" and e.get("evidence_digest") != intent_digest:
                    problems.append("visible-digest")
                if e["tool"] == "abstain":
                    stopped = True
                    reasons = {"conflict": "来源存在冲突", "missing": "材料未覆盖问题"}
                    if packet["report"] != abstention_report(e["args"]["reason"], intent_guard):
                        problems.append("render")
                    if (
                        packet["claims"]
                        or not reads
                        or reasons.get(e["args"]["reason"]) != packet["end_reason"]
                    ):
                        problems.append("abstain")
                intent = grant = None
        if kind == "rejected":
            # observe(..., rejected=True) discards the pending call and any grant.
            intent = grant = None
        if kind == "control":
            command = e["command"]
            if command in ("approve", "deny", "renew"):
                if (
                    intent is None
                    or e.get("binding") != intent
                    or type(e.get("granted")) is not bool
                    or (command != "approve" and e.get("granted"))
                ):
                    problems.append("consent")
                grant = intent if command == "approve" and e.get("granted") is True else None
            if command in ("deny", "cancel"):
                intent = grant = None
        if kind == "review":
            key = str(e["index"])
            if not 0 <= e["index"] < len(packet["claims"]):
                problems.append("review-index")
            if e["verdict"] in VERDICTS:
                reviews[key] = e["verdict"]
            elif e["verdict"] == "clear":
                reviews.pop(key, None)
            else:
                problems.append("review-verdict")
    if (
        packet["status"] == "done"
        and not packet["claims"]
        and not stopped
        and packet["end_reason"] not in ("", "旧版报告")
        and packet["report"] != INSUFFICIENT
    ):
        problems.append("render")
    if reviews != packet["reviews"]:
        problems.append("reviews")
    if totals != packet["usage"]:
        problems.append("usage")
    if not events or events[0]["detail"] != "导入旧版快照":
        if reads != [d["id"] for d in packet["evidence"]]:
            problems.append("reads")
    return sorted(set(problems))


def checked_file(parser, path):
    try:
        if path.stat().st_size > 5_000_000:
            raise ValueError
        packet = decode_object(path.read_bytes())
        problems = inspect(packet)
    except (KeyError, ValueError, TypeError, IndexError, OSError, RecursionError, AttributeError):
        parser.exit(2, "无法读取有效的证据包。\n")
    if problems:
        parser.exit(1, "不一致的字段：" + ", ".join(problems) + "\n")
    return packet


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file", type=Path)
    parser.add_argument(
        "--compare", type=Path, metavar="NEWER", help="audit both and compare citations"
    )
    args = parser.parse_args()
    packet = checked_file(parser, args.file)
    if args.compare:
        try:
            result = compare(packet, checked_file(parser, args.compare))
        except Conflict as exc:
            parser.exit(1, str(exc) + "\n")
        except (KeyError, TypeError, ValueError):
            parser.exit(2, "无法读取完整的对照字段。\n")
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return
    print(
        f"一致 · {len(packet['events'])} 个事件 · {len(packet['evidence'])} 份证据 · {len(packet['reviews'])} 条人工判断"
    )
    print("检查范围为本地记录一致性，不能证明语义正确或签发人身份。")


if __name__ == "__main__":
    main()
