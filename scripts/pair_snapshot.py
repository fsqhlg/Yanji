"""Offline XQuAD holdout checkpoint. Run this file directly with PYTHONPATH at d94c029.

PYTHONPATH=../baseline python -B scripts/pair_snapshot.py DATASET RUN_DIR --output-dir reports
Use the same output directory for later snapshots. No inference or interim scores.
"""

import argparse
import hashlib
import json
import os
from pathlib import Path

from scripts import pairs, trials
from yanji.contracts import fingerprint

# d94c029's manifest covers the executor and every case, but not scripts/pairs.py itself.
SCRIPT = "b54a8b8140c6d62f0770f13a307de89d975e8d96fff0739f0ce393853c509371"
MANIFEST = "9f48582e37da5955d05ab1485b6479b1bf0b8477ebb7230bfb69d1c80b97c63f"
OUTCOMES = {"span", "other", "abstain", "guard", "excerpt", "no_answer", "failed"}
USAGE = {"input", "output", "estimated", "calls"}
FILENAME = "pairs-holdout.partial.json"


def load(path):
    def unique(items):
        if len(dict(items)) != len(items):
            raise ValueError("Duplicate JSON field")
        return dict(items)

    return json.loads(path.read_bytes(), object_pairs_hook=unique)


def check_usage(row):
    if any(type(row[key]) is not int or row[key] < 0 for key in USAGE):
        raise ValueError("Invalid usage")


def checkpoint(cases, meta, rows):
    for case, row in zip(cases[: 2 * len(rows) : 2], rows, strict=True):
        if (
            row.keys() != USAGE | {"id", "full", "cut", "full_read", "cut_read"}
            or row["id"] != case["name"].removesuffix("-full")
            or any(
                row[v] not in OUTCOMES or type(row[v + "_read"]) is not bool
                for v in ("full", "cut")
            )
        ):
            raise ValueError("Unexpected row or case order")
        check_usage(row)
    return {
        "split": "holdout",
        "dataset_sha256": pairs.DATA_SHA,
        "script_sha256": SCRIPT,
        "manifest_sha256": MANIFEST,
        "implementation": meta["implementation"],
        "model": meta["model"],
        "hybrid": meta["hybrid"],
        "rows_sha256": fingerprint(rows),
        "rows": rows,
    }


def frozen_inputs(dataset, path):
    """Validate the full experiment and any saved prefix before using a suffix."""
    if hashlib.sha256(Path(pairs.__file__).read_bytes()).hexdigest() != SCRIPT:
        raise ValueError("Expected scripts/pairs.py from d94c029")
    cases = pairs.select(dataset.read_bytes(), "holdout")  # verifies the raw dataset hash
    meta = trials.manifest(cases, pairs.LOCAL, True)
    if fingerprint(meta) != MANIFEST:
        raise ValueError("Unexpected executor, model or case list")
    old = []
    if path.exists():
        saved = load(path)
        old = saved["rows"]
        if fingerprint(saved) != fingerprint(checkpoint(cases, meta, old)):
            raise ValueError("Inconsistent saved checkpoint")
    return cases, meta, old


def collect(dataset, root, path):
    cases, meta, old = frozen_inputs(dataset, path)

    # A fresh run may cover only the exact suffix after a previously archived prefix.
    run = load(root / "manifest.json")
    start = len(cases) - len(run["cases"])
    if not 0 <= start <= len(old) * 2 or start % 2:
        raise ValueError("Missing preceding pairs")
    suffix = cases[start:]
    if fingerprint(run) != fingerprint(trials.manifest(suffix, pairs.LOCAL, True)):
        raise ValueError("Unexpected run manifest")
    files = [root / (case["name"] + ".json") for case in suffix]
    present = [file.is_file() for file in files]
    if present != sorted(present, reverse=True):
        raise ValueError("Gap in evidence packets")
    n = sum(present) // 2 * 2  # leave an in-flight pair for the next snapshot
    for file in files[:n]:
        usage = load(file)["usage"]
        if usage.keys() != USAGE:
            raise ValueError("Unexpected usage fields")
        check_usage(usage)
    # Frozen report audits every packet, including failed jobs, before classification.
    rows = old[: start // 2] + pairs.report(suffix[:n], root, "holdout")["rows"]
    result = checkpoint(cases, meta, rows)
    if rows[: len(old)] != old:
        raise ValueError("Previous rows changed or disappeared")
    if len(rows) > len(old):
        trials.atomic_json(path, result)
    return len(rows)


def snapshot(dataset, root, output_dir):
    # Serialize competing publishers without touching the inference directory.
    if os.name == "nt":
        import msvcrt

        # A stable sidecar keeps the lock valid when the checkpoint is replaced.
        with (output_dir / ".pair-snapshot.lock").open("a+b") as lock:
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
            try:
                return collect(dataset, root, output_dir / FILENAME)
            finally:
                msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)

    import fcntl

    fd = os.open(output_dir, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        return collect(dataset, root, output_dir / FILENAME)
    finally:
        os.close(fd)


def suffix_cases(dataset, root, output_dir):
    """Only for replacing a lost workspace. Select the exact missing tail, never run it."""
    path = output_dir / FILENAME
    if not path.is_file():
        raise ValueError("Expected a saved prefix")
    if (root / "manifest.json").exists():
        # A second interruption must reuse the original suffix manifest and packets.
        snapshot(dataset, root, output_dir)
        count = len(load(root / "manifest.json")["cases"])
        cases, _, _ = frozen_inputs(dataset, path)
        return cases[len(cases) - count :]
    cases, _, rows = frozen_inputs(dataset, path)
    return cases[2 * len(rows) :]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", type=Path)
    parser.add_argument("run_dir", type=Path)
    parser.add_argument("--output-dir", type=Path, default=Path("reports"))
    args = parser.parse_args()
    try:
        count = snapshot(args.dataset, args.run_dir, args.output_dir)
    except (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError, RecursionError):
        parser.exit(1, "未更新断点。请核对冻结版本、数据、清单、已有断点与证据包。\n")
    print(f"已核对 {count} 个完整题对。断点不作为最终成绩。")


if __name__ == "__main__":
    main()
