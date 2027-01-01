"""Run local quality gates; optionally save a compact, path-free phase receipt."""

import argparse
import hashlib
import io
import json
import os
import platform
import subprocess
import sys
import time
import unittest
from datetime import UTC, datetime
from pathlib import Path


def digest():
    h = hashlib.sha256()
    files = [Path(name) for name in ["app.py", "smoke.py", "sources.json", "pyproject.toml"]]
    files.extend(Path().glob("requirements*.txt"))
    files.extend(Path("docs").glob("*-cases.citylife.json"))
    for root in ("web", "yanji", "scripts", "tests"):
        files.extend(
            f
            for f in Path(root).rglob("*")
            if f.is_file() and f.suffix in {".py", ".html", ".js", ".css", ".json", ".svg"}
        )
    for path in sorted(files):
        h.update(path.as_posix().encode() + b"\0")
        h.update(hashlib.sha256(path.read_bytes()).digest())
    return h.hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--save", metavar="PHASE", help="append one receipt to reports/checks.jsonl"
    )
    parser.add_argument(
        "--browser", action="store_true", help="include the isolated browser smoke test"
    )
    args = parser.parse_args()
    started = time.monotonic()
    code = digest()
    for names in (["check", "."], ["format", "--check", "."]):
        subprocess.run(["ruff", *names], check=True)
    suite = unittest.defaultTestLoader.discover("tests", top_level_dir=".")
    stream = io.StringIO()
    result = unittest.TextTestRunner(stream=stream, verbosity=1).run(suite)
    print(stream.getvalue(), flush=True)
    if not result.wasSuccessful():
        raise SystemExit(1)
    if args.browser:
        subprocess.run([sys.executable, "smoke.py"], check=True)
    if code != digest():
        raise SystemExit("Sources changed during checks; rerun before saving.")
    if args.save:
        data = {
            "phase": args.save,
            "utc": datetime.now(UTC).isoformat(timespec="seconds"),
            "source_sha256": code,
            "python": platform.python_version(),
            "platform": platform.system(),
            "tests_passed": result.testsRun - len(result.skipped),
            "skipped": [str(t.id()) for t, _ in result.skipped],
            "lint": "pass",
            "browser": "pass" if args.browser else "not run",
            "memory_ranker": "BGE + BM25" if os.getenv("YANJI_EMBEDDINGS") else "BM25",
            "elapsed_seconds": round(time.monotonic() - started, 2),
        }
        Path("reports").mkdir(exist_ok=True)
        with Path("reports/checks.jsonl").open("a", encoding="utf-8") as f:
            print(json.dumps(data, ensure_ascii=False), file=f, flush=True)
            os.fsync(f.fileno())
        print(json.dumps(data, ensure_ascii=False))


if __name__ == "__main__":
    main()
