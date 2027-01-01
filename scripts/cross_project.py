"""Offline cross-repository retrieval evaluation on pinned GitHub zip archives."""

import argparse
import hashlib
import io
import json
import time
import zipfile
from pathlib import Path

from yanji.projects import adaptive
from yanji.projects import investigation_bench as bench
from yanji.projects.indexing import LIMIT, Sources, analyze
from yanji.projects.retrieval import retrieve

SUITES = ("flowpay", "ruoyi-vue", "mall", "requests")


def load_suite(name, archives):
    path = bench.DOCS / f"investigation-cases.{name}.json"
    raw = path.read_bytes().replace(b"\r\n", b"\n")
    suite = json.loads(raw)
    sha = suite["sha"]
    archive = archives / (sha + ".zip")
    if archive.stat().st_size > LIMIT:
        raise ValueError("Oversized archive")
    content = archive.read_bytes()
    with zipfile.ZipFile(io.BytesIO(content)) as z:
        if z.comment != sha.encode() and not z.namelist()[0].endswith(sha + "/"):
            raise ValueError("Wrong source revision")
    data = analyze(suite["repo"], sha, content)
    cases = bench.cases(data)
    if (
        len(cases) != len(suite["cases"])
        or not cases
        or len({c["id"] for c in cases}) != len(cases)
        or len({c["question"] for c in cases}) != len(cases)
        or any(
            not c["targets"]
            or c["ref"]
            or c["split"] not in ("dev", "test")
            or c["probe"]
            and c["split"] != "test"
            for c in cases
        )
    ):
        raise ValueError("Invalid cross-project suite")
    return data, cases, hashlib.sha256(raw).hexdigest()


def measure(ranked, targets):
    # A multi-line answer may span one or several chunks. Score every target line.
    ranks = [ranked.index(t["ref"]) + 1 if t["ref"] in ranked else None for t in targets]
    hits = [n for n in ranks if n]
    return dict(
        ranks=ranks,
        matched=len(hits),
        complete=len(hits) == len(ranks),
        rr=1 / min(hits) if hits else 0,
    )


def summarize(rows, method):
    selected = [r[method] for r in rows]
    total = sum(len(r["ranks"]) for r in selected)
    matched = sum(r["matched"] for r in selected)
    return dict(
        questions=len(rows),
        targets=total,
        matched=matched,
        recall=matched / total if total else None,
        complete=sum(r["complete"] for r in selected),
        mrr=sum(r["rr"] for r in selected) / len(rows) if rows else None,
    )


def evaluate(data, cases, k=8):
    if k < 1:
        raise ValueError("Positive cutoff required")
    src = Sources(data)
    rows = []
    for case in cases:
        q = case["question"]
        row = dict(id=case["id"], split=case["split"], probe=case["probe"])
        for method, ranker in (
            ("lexical", lambda text: src.search([text], limit=k)),
            ("enhanced", lambda text: retrieve(src, text, limit=k)),
            ("adaptive", lambda text: adaptive.retrieve(src, text, limit=k)),
        ):
            start = time.perf_counter()
            ids = ranker(q)
            ms = round((time.perf_counter() - start) * 1000, 2)
            if len(ids) != len(set(ids)) or not set(ids) <= src.parts.keys():
                raise ValueError("Invalid ranking")
            row[method] = dict(measure(ids, case["targets"]), top=ids, ms=ms)
        rows.append(row)
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archives", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--k", type=int, default=8)
    args = parser.parse_args()
    results = []
    for name in SUITES:
        data, cases, digest = load_suite(name, args.archives)
        rows = evaluate(data, cases, args.k)
        test = [r for r in rows if r["split"] == "test"]
        print(name, *(summarize(test, m) for m in ("lexical", "enhanced", "adaptive")), flush=True)
        results.append(
            dict(
                repo=data["repo"],
                sha=data["sha"],
                suite=digest,
                files=len(data["files"]),
                skipped=data["skipped"],
                chunks=len(data["chunks"]),
                k=args.k,
                rows=rows,
            )
        )
    args.out.parent.mkdir(exist_ok=True, parents=True)
    args.out.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf8")


if __name__ == "__main__":
    main()
