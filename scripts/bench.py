"""Evaluate actual retrieval code on frozen C-MTEB/T2Reranking pools. Emits no corpus text."""

import argparse
import gzip
import hashlib
import json
import math
import random
import statistics
import time
from pathlib import Path

from yanji import retrieval
from yanji.semantic import REVISION, encoder, fuse

DATASET = "C-MTEB/T2Reranking"
DATA_REV = "76631901a18387f85eaa53e5450019b87ad58ef9"
DATA_SHA = "ceaf1ba1a4777dbb7aecad86fb8aa9cae7a678af6d711d5529c238e89bb6adff"
FILENAME = "data/dev-00000-of-00001-65d96bde8023d9b9.parquet"
SEED = 20261227


def measures(results, relevant):
    """IDs are unique within each pool. Missing hits and abstentions contribute zero."""
    ranks = [i + 1 for i, doc in enumerate(results[:10]) if doc["text"] in relevant]
    best = sum(1 / math.log2(2 + i) for i in range(min(len(relevant), 10)))
    return {
        "hit@3": int(any(r <= 3 for r in ranks)),
        "recall@3": sum(r <= 3 for r in ranks) / len(relevant),
        "mrr@10": 1 / ranks[0] if ranks else 0,
        "ndcg@10": sum(1 / math.log2(r + 1) for r in ranks) / best,
        "empty": int(not results),
    }


def pools(path, indices):
    import pyarrow.parquet as pq

    with path.open("rb") as f:
        if hashlib.file_digest(f, "sha256").hexdigest() != DATA_SHA:
            raise ValueError("Unexpected dataset checksum")
    rows = pq.ParquetFile(path)
    if rows.metadata.num_rows != 6129:
        raise ValueError("Unexpected benchmark size")
    i = 0
    for batch in rows.iter_batches(batch_size=32):
        for example in batch.to_pylist():
            if i in indices:
                positives = {d for d in example["positive"] if d.strip()}
                negatives = {d for d in example["negative"] if d.strip()} - positives
                if positives and negatives:
                    docs = [{"title": "", "text": d} for d in sorted(positives | negatives)]
                    random.Random(SEED + i).shuffle(docs)
                    yield i, example["query"], docs, positives
            i += 1


def evaluate(row, hybrid):
    i, query, docs, gold = row
    start = time.perf_counter()
    lexical = retrieval.rank(docs, query)
    split = time.perf_counter()
    result = {
        "i": i,
        "pool": len(docs),
        "bm25": measures(lexical, gold),
        "lex_ms": (split - start) * 1000,
    }
    if hybrid:
        combined = fuse(docs, query, lexical)
        result["hybrid"] = measures(combined, gold)
        result["full_ms"] = (time.perf_counter() - start) * 1000
    return result


def summarize(results):
    if not results:
        raise ValueError("No results")
    summary = {"queries": len(results), "candidates": sum(row["pool"] for row in results)}
    for method, timing in [("bm25", "lex_ms"), ("hybrid", "full_ms")]:
        if method not in results[0]:
            continue
        values = {
            metric: round(statistics.fmean(r[method][metric] for r in results), 6)
            for metric in results[0][method]
        }
        times = sorted(r[timing] for r in results)
        values.update(
            p50_ms=round(statistics.median(times), 2),
            p95_ms=round(times[math.ceil(len(times) * 0.95) - 1], 2),
        )
        summary[method] = values
    if "hybrid" in results[0] and len(results) > 1:
        d = [r["hybrid"]["mrr@10"] - r["bm25"]["mrr@10"] for r in results]
        mean = statistics.fmean(d)
        half = 1.96 * statistics.stdev(d) / math.sqrt(len(d))
        summary["paired_mrr"] = {
            "mean": round(mean, 6),
            "normal_ci95": [round(mean - half, 6), round(mean + half, 6)],
            "wins": sum(v > 0 for v in d),
            "losses": sum(v < 0 for v in d),
            "ties": sum(v == 0 for v in d),
        }
    return summary


def selection(limit):
    indices = list(range(6129))
    random.Random(SEED).shuffle(indices)
    return set(indices[:limit])


def settings(limit, hybrid):
    return {
        "dataset": DATASET,
        "revision": DATA_REV,
        "seed": SEED,
        "selected": limit,
        "embedding": REVISION if hybrid else None,
        "split": "dev",
        "implementation": {
            m: hashlib.sha256((Path(retrieval.__file__).parent / m).read_bytes()).hexdigest()
            for m in ("retrieval.py", "semantic.py")
        },
    }


def read_journal(raw, meta):
    """Only newline-terminated scores count. Never skip corrupt or duplicate committed rows."""
    offset = raw.rfind(b"\n") + 1
    if not offset:
        if raw:
            raise ValueError("Incomplete benchmark header")
        return [], 0
    header, *lines = raw[:offset].splitlines()
    if json.loads(header) != meta:
        raise ValueError("Different benchmark configuration. Use another result file.")
    chosen = selection(meta["selected"])
    methods = {"bm25": "lex_ms"}
    if meta["embedding"]:
        methods["hybrid"] = "full_ms"
    keys = {"i", "pool", *methods, *methods.values()}
    metrics = {"hit@3", "recall@3", "ndcg@10", "mrr@10", "empty"}
    rows = []
    for line in lines:
        row = json.loads(line)
        if (
            not isinstance(row, dict)
            or set(row) != keys
            or type(row["i"]) is not int
            or row["i"] not in chosen
            or type(row["pool"]) is not int
            or row["pool"] < 2
        ):
            raise ValueError("Invalid or duplicate query")
        chosen.remove(row["i"])
        for method, timing in methods.items():
            values = row[method]
            if (
                not isinstance(values, dict)
                or set(values) != metrics
                or not all(type(v) in (int, float) and 0 <= v <= 1 for v in values.values())
                or type(row[timing]) not in (int, float)
                or not math.isfinite(row[timing])
                or row[timing] < 0
            ):
                raise ValueError("Invalid ranking result")
        rows.append(row)
    return rows, offset


def summary_for(meta, results, raw):
    return {
        **meta,
        "dataset_sha256": DATA_SHA,
        "journal_sha256": hashlib.sha256(raw).hexdigest(),
        "excluded": meta["selected"] - len(results),
        **summarize(results),
    }


def verify_archive(directory):
    """Recompute reported aggregates using only the committed per-query scores."""
    with gzip.open(directory / "t2-public.jsonl.gz", "rb") as f:
        raw = f.read(8_388_608)
    meta = settings(6129, True)
    rows, offset = read_journal(raw, meta)
    computed = summary_for(meta, rows, raw)
    if offset != len(raw) or computed != json.loads(
        (directory / "t2-public.json").read_text("utf-8")
    ):
        raise ValueError("Archived results disagree with the summary")
    return computed


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "data",
        nargs="?",
        type=Path,
        help=f"https://huggingface.co/datasets/{DATASET}/resolve/{DATA_REV}/{FILENAME}",
    )
    parser.add_argument("--limit", type=int, default=128)
    parser.add_argument("--hybrid", action="store_true")
    parser.add_argument(
        "--verify",
        action="store_true",
        help="verify shipped scores offline, without the corpus or weights",
    )
    parser.add_argument("--output", type=Path, default=Path("artifacts/results.json"))
    args = parser.parse_args()
    if args.verify:
        result = verify_archive(Path(__file__).resolve().parents[1] / "reports")
        print(json.dumps(result, indent=2))
        return
    if not args.data or not 1 <= args.limit <= 6129 or args.output.suffix != ".json":
        parser.error("supply a parquet file, choose 1..6129 rows and use a .json output")
    chosen = selection(args.limit)
    meta = settings(args.limit, args.hybrid)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    partial = args.output.with_suffix(".jsonl")
    raw = partial.read_bytes() if partial.exists() else b""
    results, offset = read_journal(raw, meta)
    done = {row["i"]: row["pool"] for row in results}
    if offset != len(raw):
        print("Discarding an interrupted final line:", len(raw) - offset, "bytes", flush=True)
        with partial.open("r+b") as f:
            f.truncate(offset)
    with partial.open("a", encoding="utf-8", newline="\n") as f:
        if not f.tell():
            print(json.dumps(meta), file=f, flush=True)
        for row in pools(args.data, chosen):
            if row[0] in done:
                if done.pop(row[0]) != len(row[2]):
                    raise ValueError("Candidate count changed")
                continue
            if args.hybrid:
                encoder()
            results.append(evaluate(row, args.hybrid))
            print(json.dumps(results[-1]), file=f, flush=True)
            if len(results) % 100 == 0:
                print(len(results), "evaluated", flush=True)
    if done:
        raise ValueError("Journal includes unscorable queries")
    summary = summary_for(meta, results, partial.read_bytes())
    args.output.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
