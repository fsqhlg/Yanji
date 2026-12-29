"""Build the five reviewed examples into a self-contained, read-only HTML file."""

import argparse
import hashlib
import json
from base64 import b64encode
from pathlib import Path

from scripts.audit import inspect
from yanji.contracts import MAX_STEPS, compact, fingerprint, request_estimate
from yanji.examples import ARCHIVES

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"
# A new recording, even one with valid receipts, requires a deliberate publication review.
REVIEWED = "2f30e20d4cfa747c8845f26763b6b953a153b23ff29707b69b3cfb05d4d4fa26"


def recordings():
    packets = {
        key: json.loads((ROOT / "reports" / name).read_bytes()) for key, name in ARCHIVES.items()
    }
    if fingerprint(packets) != REVIEWED:
        raise ValueError("Recordings changed. Review them for publication before rebuilding.")
    for key, packet in packets.items():
        if errors := inspect(packet):
            raise ValueError(f"{key}: {errors}")
    return packets


def encode(data: bytes) -> str:
    return b64encode(data).decode("ascii")


def module(name: str) -> str:
    # Data URLs have no relative base. Resolve the four shared modules via an import map.
    source = (WEB / name).read_text("utf-8").replace("from './", "from 'yanji/")
    return "data:text/javascript;base64," + encode(source.encode())


def csp_hash(text):
    return "'sha256-" + encode(hashlib.sha256(text.encode()).digest()) + "'"


def render():
    packets = compact(recordings()).replace("<", r"\u003c")
    names = ("icons.js", "ui.js", "run.js", "replay.js")
    imports = compact({"imports": {"yanji/" + name: module(name) for name in names}})
    mark = "data:image/svg+xml;base64," + encode((WEB / "mark.svg").read_bytes())
    css = (
        (WEB / "style.css").read_text("utf-8")
        + """
header {width:min(1240px,93%);margin:auto;padding:0;border-bottom:1px solid var(--line)}
header .brand {margin:0 auto 0 0}
"""
    )
    policy = (
        f"default-src 'none'; script-src data: {csp_hash(imports)}; style-src {csp_hash(css)}; "
        "connect-src 'none'; img-src data:; base-uri 'none'; form-action 'none'"
    )
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="{policy}">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>研迹 · 离线运行回放</title>
<link rel="icon" href="{mark}">
<style>{css}</style>
<script type="importmap">{imports}</script>
</head>
<body>
<main>
<header>
<div class="brand"><img src="{mark}" width="34" height="34" alt="">研迹 <span>YANJI</span></div>
<button id="guide" class="link" type="button">离线回放说明</button>
</header>
<section id="studyPage" class="page">请下载文件并用支持 JavaScript 和模块导入映射的新版浏览器打开。</section>
</main>
<div id="notice" hidden role="status" aria-live="polite"></div>
<dialog id="modal" aria-labelledby="caption">
<div class="row"><h2 id="caption"></h2><button class="icon" aria-label="关闭" id="close"></button></div>
<div id="modalBody"></div>
</dialog>
<script id="packets" data-steps="{MAX_STEPS}" data-reserve="{request_estimate(0)}" type="application/json">{packets}</script>
<script type="module" src="{module("offline.js")}"></script>
</body>
</html>
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("artifacts/yanji-replay.html"))
    path = parser.parse_args().output
    if path.suffix.lower() != ".html":
        parser.error("Output must be an HTML file.")
    result = render().encode()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(result)
    print(f"{path} · {len(result)} bytes · {hashlib.sha256(result).hexdigest()}")


if __name__ == "__main__":
    main()
