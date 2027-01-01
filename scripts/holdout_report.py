"""Recount the published, redacted holdout results offline. No provider access."""

import json
import math
from collections import Counter
from pathlib import Path
from statistics import mean

DATA = Path(__file__).resolve().parents[1] / "docs" / "holdout-02.json"
VERSIONS = ("baseline", "merged")
STYLES = ("natural", "symbol")


def load():
    return json.loads(DATA.read_text(encoding="utf-8"))


def validate(study, *, versions=VERSIONS):
    repos = [p["repo"] for p in study["repos"]]
    cases = study["cases"]
    if len(set(repos)) != 4 or len(cases) != 24 or len({c["id"] for c in cases}) != 24:
        raise ValueError("Expected four repositories and 24 distinct cases")
    counts = Counter((c["repo"], c["style"]) for c in cases)
    for repo in repos:
        if [counts[repo, s] for s in STYLES] != [4, 2]:
            raise ValueError(f"Unexpected question mix in {repo}")
    for case in cases:
        refs = case["targets"]
        if not refs or len(refs) != len(set(refs)):
            raise ValueError(f"Invalid reference list for {case['id']}")
        for version in versions:
            row = case[version]
            cited = row["cited"]
            if (
                row["grade"] not in {"A", "P", "X", "N", "F"}
                or type(row["calls"]) is not int
                or not 0 <= row["calls"] <= study["max_calls"]
                or type(row["tokens"]) is not int
                or row["tokens"] < 0
                or not math.isfinite(row["seconds"])
                or row["seconds"] < 0
                or len(set(cited)) != len(cited)
                or any(type(i) is not int or not 1 <= i <= len(refs) for i in cited)
            ):
                raise ValueError(f"Invalid metrics for {case['id']} {version}")


def summarize(cases, version):
    rows = [c[version] for c in cases]
    return {
        "correct": sum(r["grade"] == "A" for r in rows),
        "total": len(rows),
        "wrong": sum(r["grade"] == "X" for r in rows),
        "cited": sum(len(r["cited"]) for r in rows),
        "targets": sum(len(c["targets"]) for c in cases),
        "calls": sum(r["calls"] for r in rows),
        "tokens": sum(r["tokens"] for r in rows),
        "seconds": round(mean(r["seconds"] for r in rows), 2),
    }


def paired(cases):
    return Counter(tuple(case[v]["grade"] == "A" for v in VERSIONS) for case in cases)


def main():
    study = load()
    validate(study)
    cases = study["cases"]
    groups = {"all": cases}
    for field, names in (("style", STYLES), ("repo", [p["repo"] for p in study["repos"]])):
        for name in names:
            groups[name] = [c for c in cases if c[field] == name]
    print("group\tversion\tcorrect\twrong\tcited\tcalls\ttokens\tmean_s")
    for name, group in groups.items():
        for version in VERSIONS:
            s = summarize(group, version)
            print(
                f"{name}\t{version}\t{s['correct']}/{s['total']}\t{s['wrong']}\t"
                f"{s['cited']}/{s['targets']}\t{s['calls']}\t{s['tokens']}\t{s['seconds']}"
            )
    counts = paired(cases)
    print(
        f"merged only {counts[False, True]}, baseline only {counts[True, False]}, "
        f"both {counts[True, True]}, neither {counts[False, False]}"
    )


if __name__ == "__main__":
    main()
