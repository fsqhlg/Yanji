"""Explicit operator download. No model repository code is executed."""

import argparse
import tempfile
from pathlib import Path

import httpx

from yanji.semantic import FILES, REVISION, checked


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("path", type=Path)
    root = parser.parse_args().path
    root.mkdir(parents=True, exist_ok=True)
    for name, digest in FILES.items():
        dest = root / Path(name).name
        if dest.is_file() and checked(dest) == digest:
            continue
        url = f"https://huggingface.co/Xenova/bge-small-zh-v1.5/resolve/{REVISION}/{name}"
        with tempfile.TemporaryDirectory(dir=root) as tmp:
            path = Path(tmp) / dest.name
            with (
                httpx.stream("GET", url, follow_redirects=True, timeout=120) as r,
                path.open("wb") as out,
            ):
                r.raise_for_status()
                for block in r.iter_bytes():
                    out.write(block)
                    if out.tell() > 30_000_000:
                        raise ValueError("unexpected file size")
            if checked(path) != digest:
                raise ValueError("model integrity check failed")
            path.replace(dest)
        print(f"Verified {dest}")


if __name__ == "__main__":
    main()
