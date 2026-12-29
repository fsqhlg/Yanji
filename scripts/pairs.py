"""Paired XQuAD-zh evidence removal experiment. Only the loopback model sees the examples."""

import argparse
import hashlib
import json
import re
import unicodedata
from collections import Counter
from pathlib import Path

from scripts import trials
from yanji.contracts import fingerprint
from yanji.model import Model
from yanji.retrieval import terms

DATA_SHA = "691d0b3359bc6b8faa8de931dfdfe21d50a65861ae348e32a0d1a0190b0c8835"
LOCAL = Model("qwen3-1.7b", "http://127.0.0.1:8032/v1/chat/completions", True)


def normalized(text):
    return "".join(unicodedata.normalize("NFKC", text).casefold().split())


def examples(article):
    """One short paragraph fits in an entire read. Do not sample on model outputs."""
    for paragraph in article["paragraphs"]:
        full = paragraph["context"]
        if len(full) > 340:
            continue
        for qa in paragraph["qas"]:
            question = qa["question"]
            answer = qa["answers"][0]
            gold, start = answer["text"], answer["answer_start"]
            if full[start : start + len(gold)] != gold or full.count(gold) != 1:
                continue
            key = normalized(gold)
            if not 2 <= len(key) <= 30 or key in normalized(question):
                continue
            sentences = re.split(r"(?<=[。！？!?])", full)
            cut = "".join(s for s in sentences if gold not in s).strip()
            if not 40 <= len(cut) < len(full) or key in normalized(cut):
                continue
            if not set(terms(question)).intersection(terms(cut)):
                continue
            yield qa["id"], question, full, cut, gold


def articles(blob, split):
    if hashlib.sha256(blob).hexdigest() != DATA_SHA:
        raise ValueError("Unexpected XQuAD data revision")
    ordered = sorted(json.loads(blob)["data"], key=lambda a: fingerprint(a["title"]))
    offset = {"explore": 0, "holdout": 1}[split]
    return ordered[offset::2]


def select(blob, split):
    cases = []
    for article in articles(blob, split):
        ident, question, full, cut, answer = min(
            examples(article), key=lambda entry: fingerprint(entry[0])
        )
        for variant, text in (("full", full), ("cut", cut)):
            # Only the question and document are passed to Study, never ID, gold or the label.
            cases.append(
                {
                    "name": ident + "-" + variant,
                    "topic": question,
                    "source": "notes",
                    "notes": [{"title": "参考资料", "text": text}],
                    **({"checks": [[answer]]} if variant == "full" else {"stop": "材料未覆盖问题"}),
                }
            )
    return cases


def outcome(packet, answer):
    if packet["status"] != "done":
        return "failed"
    if packet["end_reason"] == "模型归纳":
        present = any(normalized(answer) in normalized(c["text"]) for c in packet["claims"])
        return "span" if present else "other"
    if packet["claims"]:
        return "excerpt"
    if packet["end_reason"] == "材料未覆盖问题":
        return "guard" if "guard" in packet["events"][-2] else "abstain"
    return "no_answer"


def summarize(rows):
    counts = {v: dict(sorted(Counter(r[v] for r in rows).items())) for v in ("full", "cut")}
    return {
        "pairs": len(rows),
        **counts,
        "full_span_and_cut_explicit_stop": sum(
            r["full"] == "span" and r["cut"] in ("abstain", "guard") for r in rows
        ),
        "requests": sum(r["calls"] for r in rows),
        "input_tokens": sum(r["input"] for r in rows),
        "output_tokens": sum(r["output"] for r in rows),
        "estimated_tokens": sum(r["estimated"] for r in rows),
    }


def report(cases, root, split):
    """Release only dataset IDs, outcomes, costs and provenance. No source text."""
    meta = json.loads((root / "manifest.json").read_bytes())
    rows = []
    for full, cut in zip(cases[::2], cases[1::2], strict=True):
        id_ = full["name"].removesuffix("-full")
        row = {"id": id_}
        for variant, case in (("full", full), ("cut", cut)):
            name = id_ + "-" + variant
            packet = json.loads((root / (name + ".json")).read_bytes())
            trials.result_for(case, packet)
            if (
                name != case["name"]
                or meta["cases"][name] != fingerprint(case)
                or packet["model"] != meta["model"]
                or packet["hybrid"] != meta["hybrid"]
                or any(doc["text"] != case["notes"][0]["text"] for doc in packet["candidates"])
            ):
                raise ValueError("Unexpected pairing or evidence")
            row[variant] = outcome(packet, full["checks"][0][0])
            row[variant + "_read"] = bool(packet["evidence"])
            for key, value in packet["usage"].items():
                row[key] = row.get(key, 0) + value
        rows.append(row)
    return {
        "dataset_sha256": DATA_SHA,
        "split": split,
        "implementation": meta["implementation"],
        "model": meta["model"],
        "hybrid": meta["hybrid"],
        "summary": summarize(rows),
        "rows": rows,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", type=Path)
    parser.add_argument("--split", choices=["explore", "holdout"], required=True)
    parser.add_argument(
        "--output", type=Path, required=True, help="A fresh directory under artifacts/"
    )
    parser.add_argument("--resume", action="store_true")
    args = parser.parse_args()
    cases = select(args.dataset.read_bytes(), args.split)
    trials.run_suite(cases, LOCAL, True, args.output, args.resume)
    data = report(cases, args.output, args.split)
    trials.atomic_json(args.output / "counts.json", data)
    print(json.dumps(data["summary"], indent=2))


if __name__ == "__main__":
    main()
