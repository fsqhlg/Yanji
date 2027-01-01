"""Score citations against fixed, commit-specific source lines after inference."""

import hashlib
import json
from pathlib import Path

from .verification import verify

DOCS = Path(__file__).resolve().parents[2] / "docs"


def cases(data):
    parts = {(data["files"][p["file"]]["path"], p["name"]): [] for p in data["chunks"]}
    for p in data["chunks"]:
        parts[data["files"][p["file"]]["path"], p["name"]].append(p)
    result = []
    for path in sorted(DOCS.glob("investigation-cases.*.json")):
        suite = json.loads(path.read_text(encoding="utf8"))
        if (suite["repo"], suite["sha"]) != (data["repo"], data["sha"]):
            continue
        for case in suite["cases"]:
            targets = []
            for t in case["targets"]:
                n = t["line"]
                found = [
                    p
                    for p in parts.get((t["path"], t["symbol"]), [])
                    if p["start"] <= n <= p["end"]
                ]
                if len(found) != 1:
                    raise ValueError("评测标注与当前快照不一致。")
                line = data["files"][found[0]["file"]]["lines"][n - 1].strip()
                matches = (
                    hashlib.sha256(line.encode()).hexdigest() == t["sha256"]
                    if "sha256" in t
                    else line == t["quote"].strip()
                )
                if not matches:
                    raise ValueError("评测标注与当前快照不一致。")
                targets.append(dict(label=t["label"], ref=found[0]["id"], line=n))
            result.append(dict(case, targets=targets))
    return result


def score(data, case, run):
    if (run["pid"], run["sha"], run["question"], run["ref"]) != (
        data["id"],
        data["sha"],
        case["question"],
        case["ref"],
    ):
        raise ValueError("调查和题目不匹配。")
    read = {
        (a["ref"], a["line"], a["quote"])
        for s in run["steps"]
        if not s.get("skipped")
        for a in s["anchors"]
    }
    review = verify(data, run)
    cited = {(a["ref"], a["line"]) for i in review["items"] for a in i["anchors"]}
    parts = {p["id"]: p for p in data["chunks"]}
    targets = []
    for target in case["targets"]:
        ref, n = target["ref"], target["line"]
        raw = data["files"][parts[ref]["file"]]["lines"][n - 1]
        targets.append(dict(target, read=(ref, n, raw) in read, cited=(ref, n) in cited))
    return dict(
        total=len(targets),
        read=sum(t["read"] for t in targets),
        cited=sum(t["cited"] for t in targets),
        targets=targets,
        conflicts=review["stats"]["conflicts"],
    )


def results(data, runs):
    rows = cases(data)
    for case in rows:
        case["runs"] = []
        for run in runs:
            if (run["question"], run["ref"]) != (case["question"], case["ref"]):
                continue
            row = {
                k: run[k]
                for k in ("id", "status", "created", "model", "calls", "tokens", "max_calls")
            }
            if run["status"] == "done":
                row.update(score(data, case, run))
            case["runs"].append(row)
    return rows
