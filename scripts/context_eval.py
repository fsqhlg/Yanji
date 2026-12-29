"""Probe information retention under a byte budget. Synthetic inputs, no provider calls."""

import argparse
import json
from pathlib import Path

from yanji.context import build_context
from yanji.contracts import CONTEXT_BYTES, Study, initial
from yanji.retrieval import add_candidates, excerpt
from yanji.skills import skill


def fixture(position, fill="🧭", *, distractor=False):
    """Long questions, tool results and high-byte-width text force pressure on evidence."""
    s = initial(
        Study(topic="巡检记录保留多久？" + fill * 190, model=True, skill="compare"),
        "fixture",
        skill("compare"),
        [],
        [],
    )
    s["plan"] = [label + fill * 110 for label in ("巡检记录", "保留期限", "核对版本")]
    s["queries"] = [{"tool": "search", "query": str(i) + fill * 190, "ids": []} for i in range(3)]
    s["step"] = 11
    s["observations"] = [
        {"step": i, "tool": "read", "result": "已读取" + fill * 175} for i in range(1, 11)
    ] + [{"step": 11, "tool": "rejected", "result": "核对引用编号"}]
    docs = []
    needles = []
    for i in range(5):
        needle = f"巡检记录保留 {23 + i} 天。"
        needles.append(needle)
        text = fill * position + needle + fill * (340 - position - len(needle))
        if distractor:
            decoy = "巡检记录保留多久？核对版本和保留期限，请咨询管理员。"
            text = decoy + text[len(decoy) :] if position >= 160 else text[: -len(decoy)] + decoy
        docs.append(
            {
                "title": f"规程 {i}" + fill * 120,
                "url": f"https://example.org/rule/{i}",
                "text": text,
            }
        )
    add_candidates(s, docs, "notes")
    s["evidence"] = [excerpt(d, s["topic"]) for d in s["candidates"]]
    return s, needles


def evaluate(distractor=False, *, escaped=False):
    rows = []
    for position in range(0, 321, 20):
        state, needles = fixture(position, "\x01" if escaped else "🧭", distractor=distractor)
        payload, stats = build_context(state)
        body = json.loads(payload["messages"][1]["content"])
        focus = prefix = fixed = 0
        for needle, e, shown in zip(needles, state["evidence"], body["evidence"], strict=True):
            lo, hi = stats["spans"][e["id"]]
            if shown["text"] != e["text"][lo:hi] or shown["id"] != e["id"]:
                raise ValueError("Incorrect span")
            fixed += int(needle in e["text"][:200])
            focus += int(needle in shown["text"])
            prefix += int(needle in e["text"][: hi - lo])
        rows.append(
            {
                "position": position,
                "before_bytes": stats["before_bytes"],
                "bytes": stats["bytes"],
                "first_200": fixed,
                "prefix": prefix,
                "focus": focus,
            }
        )
    return {
        "kind": "synthetic evidence windows, no LLM",
        "budget_bytes": CONTEXT_BYTES,
        "cases": len(rows),
        "sentences": 5 * len(rows),
        "max_prompt_bytes": max(r["bytes"] for r in rows),
        "first_200_matches": sum(r["first_200"] for r in rows),
        "prefix_matches": sum(r["prefix"] for r in rows),
        "focused_matches": sum(r["focus"] for r in rows),
        "rows": rows,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    result = {
        "simple": evaluate(),
        "distractor": evaluate(True),
        "escaped": evaluate(escaped=True),
        "escaped_distractor": evaluate(True, escaped=True),
    }
    if args.output:
        args.output.write_text(json.dumps(result, indent=2) + "\n", "utf-8")
    for name, data in result.items():
        print(name, {k: v for k, v in data.items() if k != "rows"})


if __name__ == "__main__":
    main()
