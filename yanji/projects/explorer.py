"""Read-only inspection of indexed snapshots, independent of the local model."""

import json
from pathlib import Path

from .branches import analyze_branches
from .indexing import Sources
from .retrieval import ranked
from .tracing import build_trace

ROOT = Path(__file__).resolve().parents[2]


def inspect_trace(data, ref, depth=8):
    trace = build_trace(data, ref, depth=depth)
    trace["branches"] = analyze_branches(data, ref, trace["edges"])
    # Choose a method with several visible alternatives as an optional exercise.
    # Use only the loaded project. Never infer an edge from the generated map.
    overview = data["map"].get("review", data["map"])
    options = [ref] + [s["ref"] for s in overview["steps"]]
    options += [edge["source"] for edge in trace["edges"]]
    choices = []
    for key in list(dict.fromkeys(options))[:14]:
        result = trace["branches"] if key == ref else analyze_branches(data, key, trace["edges"])
        if result["paths"]:
            targets = [
                e["target"] for e in trace["edges"] if e["source"] == key and e["kind"] == "call"
            ]
            choices.append(
                dict(ref=key, count=len(result["paths"]), repeats=len(targets) - len(set(targets)))
            )
    trace["choices"] = sorted(choices, key=lambda r: (-r["repeats"], -r["count"]))
    return trace


def locate(data, text):
    src = Sources(data)
    hits = ranked(src, text, limit=8)
    for row in hits:
        ref = row["ref"]
        part = src.parts[ref]
        lines = src.body(ref).splitlines()
        tokens = set(row["matched"] + row["expanded"])

        def score(pair, tokens=tokens):
            i, line = pair
            lower = line.lower()
            weight = sum(1 for t in tokens if t in lower)
            comment = line.lstrip().startswith(("#", "//", "*", "import ", "package "))
            return (not comment and weight > 0, weight, -i)

        offset, snippet = max(enumerate(lines), key=score, default=(0, ""))
        row.update(line=part["start"] + offset, snippet=snippet.strip()[:260])
    return dict(hits=hits)


def assessment(data):
    """Only run a labelled suite against its exact repository and commit."""
    for path in sorted((ROOT / "docs").glob("project-cases.*.json")):
        suite = json.loads(path.read_text(encoding="utf-8"))
        if (suite["repo"].casefold(), suite["sha"]) != (data["repo"].casefold(), data["sha"]):
            continue
        from scripts.evaluate_projects import evaluate, target_refs

        report = evaluate(data, suite["cases"], k=8)
        src = Sources(data)
        for row in report["results"]:
            for target in row["targets"]:
                target["ref"] = min(target_refs(src, target), key=lambda k: src.parts[k]["start"])
        return report
    return {"results": [], "repo": data["repo"], "sha": data["sha"]}
