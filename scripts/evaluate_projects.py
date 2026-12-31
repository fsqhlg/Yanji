"""Reproducible source retrieval probes, with no model, network or database writes.

Run python -m scripts.evaluate_projects --db PATH --project ID --k 8.
The bundled cases pin a public commit. Pass a list of cases to evaluate() for
other snapshots. Method targets require the declaration chunk, not mentions or
chunks from another file. A file target accepts any chunk from the named file.

At cutoff k, hit_rate is the fraction of questions with any hit, complete
counts questions with all targets, recall is the fraction of all expected
targets retrieved (micro), and mrr averages reciprocal first ranks, zero on a
miss. These metrics assess location only, not the correctness of AI answers.
"""

import argparse
import json
import sqlite3
from contextlib import closing
from pathlib import Path

from yanji.projects.indexing import Sources

try:
    from yanji.projects.retrieval import retrieve
except ModuleNotFoundError as exc:
    if exc.name != "yanji.projects.retrieval":
        raise
    retrieve = None

CASES = Path(__file__).resolve().parents[1] / "docs" / "project-cases.citylife.json"


def load_snapshot(db, project):
    uri = Path(db).resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as conn:
        row = conn.execute("SELECT data FROM projects WHERE id=?", (project,)).fetchone()
    if row is None:
        raise ValueError("找不到指定快照")
    return json.loads(row[0])


def target_refs(src, target):
    file, symbol = target["file"], target.get("symbol")
    candidates = [
        i
        for i, f in enumerate(src.data["files"])
        if f["path"] == file or ("/" not in file and f["path"].split("/")[-1] == file)
    ]
    if len(candidates) != 1:
        raise ValueError(f"文件目标不存在或不唯一，请核对路径 {file}")
    refs = {
        k
        for k, part in src.parts.items()
        if part["file"] == candidates[0]
        and (symbol is None or (part["fn"] and part["name"] == symbol))
    }
    if not refs or (symbol is not None and len(refs) != 1):
        raise ValueError(f"目标不存在或重名，请核对语法解析和快照版本 {file} {symbol}")
    return refs


def _score(src, refs, ranked, k):
    ids = ranked[:k]
    if len(set(ids)) != len(ids) or any(key not in src.parts for key in ids):
        raise ValueError("检索结果包含重复或不存在的片段")
    ranks = [next((i for i, key in enumerate(ids, 1) if key in target), None) for target in refs]
    found = [r for r in ranks if r is not None]
    return dict(ids=ids, ranks=ranks, first_rank=min(found, default=None), matched=len(found))


def _metrics(results, name, total):
    rows = [r[name] for r in results]
    hits = sum(r["matched"] > 0 for r in rows)
    matched = sum(r["matched"] for r in rows)
    rr = sum(1 / r["first_rank"] for r in rows if r["first_rank"])
    return dict(
        hits=hits,
        hit_rate=hits / len(rows),
        complete=sum(r["matched"] == len(r["ranks"]) for r in rows),
        matched=matched,
        recall=matched / total,
        mrr=rr / len(rows),
    )


def evaluate(data, cases=None, k=8):
    """Compare the same snapshot, question, targets and cutoff for each method."""
    if type(k) is not int or k < 1:
        raise ValueError("k 必须为正整数")
    if cases is None:
        bundle = json.loads(CASES.read_text(encoding="utf-8"))
        if data["repo"].casefold() != bundle["repo"].casefold() or data["sha"] != bundle["sha"]:
            raise ValueError("默认评测仅适用于题库指定的 CityLife 仓库和提交")
        cases = bundle["cases"]
    if not cases or len({c["id"] for c in cases}) != len(cases):
        raise ValueError("题库不能为空且问题编号必须唯一")
    # Do not pass reviewed answers, user-provided claims or model results to retrieval.
    src = Sources({key: data[key] for key in ("repo", "sha", "files", "chunks")})
    results = []
    total = 0
    for case in cases:
        question = case["question"]
        refs = [target_refs(src, t) for t in case["targets"]]
        if not question.strip() or not refs or len(set.union(*refs)) != sum(map(len, refs)):
            raise ValueError("每题须有问题和互不重叠的目标位置")
        total += len(refs)
        row = dict(
            id=case["id"],
            question=question,
            targets=case["targets"],
            baseline=_score(src, refs, src.search([question], limit=k), k),
            enhanced=None,
        )
        if retrieve is not None:
            row["enhanced"] = _score(src, refs, retrieve(src, question, limit=k), k)
        results.append(row)
    return dict(
        repo=data["repo"],
        sha=data["sha"],
        k=k,
        count=len(results),
        target_count=total,
        baseline=_metrics(results, "baseline", total),
        enhanced=_metrics(results, "enhanced", total) if retrieve is not None else None,
        results=results,
    )


def main():
    parser = argparse.ArgumentParser(description="只读评估指定快照上的源码检索")
    parser.add_argument("--db", required=True, type=Path)
    parser.add_argument("--project", required=True)
    parser.add_argument("--k", type=int, default=8)
    args = parser.parse_args()
    try:
        report = evaluate(load_snapshot(args.db, args.project), k=args.k)
    except (sqlite3.Error, ValueError, OSError) as exc:
        parser.error(str(exc))
    print(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
