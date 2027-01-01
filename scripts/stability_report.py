"""Recount the three frozen regressions against the original public question IDs."""

import json
import re
from pathlib import Path

from scripts import holdout_report as holdout

DATA = Path(__file__).resolve().parents[1] / "docs" / "stability-03.json"
ROUNDS = ("r1", "r2", "r3")


def load():
    return json.loads(DATA.read_text(encoding="utf-8"))


def join_runs(study, runs):
    """Require all rounds for all questions, even for missing or failed answers."""
    holdout.validate(study)
    versions = runs["versions"]
    if runs["protocol_sha256"] != study["protocol_sha256"]:
        raise ValueError("Question set mismatch")
    hashes = [v["freeze_sha256"] for v in versions]
    if (
        len(hashes) != 3
        or len(set(hashes)) != 3
        or not all(re.fullmatch("[0-9a-f]{64}", h) for h in hashes)
    ):
        raise ValueError("Expected three distinct freezes")
    joined = []
    for version in versions:
        rows = version["cases"]
        if set(rows) != {c["id"] for c in study["cases"]}:
            raise ValueError("Case IDs differ from the original holdout")
        cases = [
            {**case, **dict(zip(ROUNDS, rows[case["id"]], strict=True))} for case in study["cases"]
        ]
        holdout.validate({**study, "cases": cases}, versions=ROUNDS)
        joined.append(cases)
    return joined


def summarize(cases):
    rounds = [holdout.summarize(cases, name) for name in ROUNDS]
    unstable = [c["id"] for c in cases if any(c[name]["grade"] != "A" for name in ROUNDS)]
    return {
        "rounds": [r["correct"] for r in rounds],
        "correct": sum(r["correct"] for r in rounds),
        "attempts": len(cases) * len(ROUNDS),
        "stable": len(cases) - len(unstable),
        "unstable": unstable,
        **{k: sum(r[k] for r in rounds) for k in ("cited", "targets", "calls", "tokens")},
    }


def main():
    study = holdout.load()
    versions = join_runs(study, load())
    for i, cases in enumerate(versions, 1):
        print(f"v{i}", summarize(cases))
    final = versions[-1]
    for key, values in (("repo", [p["repo"] for p in study["repos"]]), ("style", holdout.STYLES)):
        for value in values:
            print(value, summarize([c for c in final if c[key] == value]))
    print("original misses", summarize([c for c in final if c["merged"]["grade"] != "A"]))


if __name__ == "__main__":
    main()
