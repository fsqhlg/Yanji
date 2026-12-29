"""Compare saved research results without reusing local D numbers as document identities."""

import re
from difflib import SequenceMatcher

from .contracts import fingerprint
from .report import verify
from .store import Conflict


def _side(state):
    checks = verify(state)
    if (
        checks["linked"] != len(state["claims"])
        or not all(checks["spans"].values())
        or len(checks["spans"]) != len(state["evidence"])
    ):
        raise Conflict("引用与快照不一致，请先核对原文")
    evidence = {}
    for e in state["evidence"]:
        # The digest binds the source URL, title, offset and underlying text. The
        # same chunk can be read through a different window or via a bookmark.
        key = fingerprint([e["digest"], e["start"], e["end"], e["origin"], e.get("bookmark")])
        evidence[e["id"]] = {
            "id": e["id"],
            "key": key,
            "title": e["title"],
            "text": e["text"],
            "start": e["offset"] + e["start"],
            "end": e["offset"] + e["end"],
        }
    claims = [{"text": c["text"], "refs": c["refs"], "change": "only"} for c in state["claims"]]
    return {
        **{k: state[k] for k in ("id", "version", "skill", "hybrid", "created", "end_reason")},
        "model": state["model_id"] if "model_id" in state else state["model"],
        "evidence": evidence,
        "claims": claims,
    }


def _key(side, claim):
    return tuple(sorted(side["evidence"][ref]["key"] for ref in claim["refs"]))


def _highlight(left, right):
    """Highlight edits only when there is one similar unmatched line on each side."""
    old, new = [[c for c in side["claims"] if c["change"] == "only"] for side in (left, right)]
    if len(old) != 1 or len(new) != 1 or max(len(old[0]["text"]), len(new[0]["text"])) > 600:
        return
    # Keep whole numbers together so changing 14 to 45 highlights both complete values.
    first, last = [
        re.findall(r"\d+(?:[.,]\d+)*|[a-zA-Z]+|\s+|.", entry["text"]) for entry in (old[0], new[0])
    ]
    match = SequenceMatcher(None, first, last, autojunk=False)
    if match.ratio() < 0.65:
        return
    a, b = [], []
    for op, i, j, k, m in match.get_opcodes():
        if i < j:
            a.append(["".join(first[i:j]), op != "equal"])
        if k < m:
            b.append(["".join(last[k:m]), op != "equal"])
    old[0]["segments"], new[0]["segments"] = a, b


def compare(before, after):
    """Multiset comparison. Match exact citations first, then equal text with changed support."""
    if before["status"] != "done" or after["status"] != "done":
        raise Conflict("两项研究都完成后才能对照")
    if before["topic"] != after["topic"] or before["source"] != after["source"]:
        raise Conflict("只能对照问题和资料来源类型相同的研究")
    left, right = _side(before), _side(after)
    for kind in ("same", "relinked"):
        for old in left["claims"]:
            if old["change"] != "only":
                continue
            for new in right["claims"]:
                if new["change"] != "only" or new["text"] != old["text"]:
                    continue
                if kind == "same" and _key(left, old) != _key(right, new):
                    continue
                old["change"] = new["change"] = kind
                break
    _highlight(left, right)
    old_keys = {entry["key"] for entry in left["evidence"].values()}
    new_keys = {entry["key"] for entry in right["evidence"].values()}
    return {
        "before": left,
        "after": right,
        "same": sum(c["change"] == "same" for c in left["claims"]),
        "relinked": sum(c["change"] == "relinked" for c in left["claims"]),
        "common_evidence": len(old_keys & new_keys),
    }
