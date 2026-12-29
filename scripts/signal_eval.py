"""Measure a review cue on disjoint XQuAD topics. Only calibration uses optional BGE."""

import argparse
import json
from functools import lru_cache
from pathlib import Path

from scripts.pairs import DATA_SHA, articles, examples
from yanji.relevance import overlap, sentences, weak_match
from yanji.retrieval import terms
from yanji.semantic import encoder


@lru_cache(maxsize=24)
def vectors(text):
    encode = encoder()
    return encode(sentences(text)), encode([text])[0]


def scores(question, text, query_vector=None):
    matched, total = overlap(question, text)
    result = {"sentence_overlap": matched / total}
    if query_vector is not None:
        vocabulary = set(terms(question))
        passage, whole = vectors(text)
        dense = passage @ query_vector
        parts = [len(vocabulary.intersection(terms(s))) / total for s in sentences(text)]
        result.update(
            paragraph_overlap=len(vocabulary.intersection(terms(text))) / total,
            sentence_vector=float(max(dense)),
            paragraph_vector=float(whole @ query_vector),
            combined=max(float(d) + 0.15 * f for d, f in zip(dense, parts, strict=True)),
        )
    return result


def summarize(rows, threshold):
    full, cut = zip(*rows, strict=True)
    # Use half credit for ties. This compares entire distributions, not just matched pairs.
    auc = sum((x > y) + 0.5 * (x == y) for x in full for y in cut) / len(rows) ** 2
    return {
        "threshold": round(threshold, 9),
        "full_flagged": sum(x < threshold for x in full),
        "cut_flagged": sum(x < threshold for x in cut),
        "roc_auc": round(auc, 6),
    }


def evaluate(blob, split, *, compare=False):
    if compare and split != "explore":
        raise ValueError("Compare methods on exploratory topics only")
    topics = articles(blob, split)
    results = {}
    flagged = [0, 0]
    for article in topics:
        for _, question, full, cut, _ in examples(article):
            q = (
                encoder()(["为这个句子生成表示以用于检索相关文章：" + question])[0]
                if compare
                else None
            )
            a, b = scores(question, full, q), scores(question, cut, q)
            for key in a:
                results.setdefault(key, []).append((a[key], b[key]))
            for index, text in enumerate((full, cut)):
                flagged[index] += weak_match(question, text) is not None
    methods = {}
    for key, rows in results.items():
        # The largest strict lower tail at the 10% budget. No fitting on holdout.
        threshold = sorted(x for x, _ in rows)[len(rows) // 10] if split == "explore" else 2 / 9
        methods[key] = summarize(rows, threshold)
    selected = methods["sentence_overlap"]
    if flagged != [selected["full_flagged"], selected["cut_flagged"]]:
        raise ValueError("The runtime rule differs from the preselected threshold")
    return {
        "dataset_sha256": DATA_SHA,
        "split": split,
        "topics": len(topics),
        "pairs": len(results["sentence_overlap"]),
        "methods": methods,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", type=Path)
    parser.add_argument("--split", choices=["explore", "holdout"], required=True)
    parser.add_argument(
        "--compare", action="store_true", help="Compare with BGE on exploration topics"
    )
    args = parser.parse_args()
    print(
        json.dumps(evaluate(args.dataset.read_bytes(), args.split, compare=args.compare), indent=2)
    )


if __name__ == "__main__":
    main()
