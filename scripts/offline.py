"""Run a local benchmark in a fresh loopback-only Linux network namespace."""

import argparse
import hashlib
import os
import re
import runpy
import shutil
import socket
import subprocess
import sys
import tarfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WEIGHTS = "061b54daade076b5d3362dac252678d17da8c68f07560be70818cace6590cb1a"
SERVER = "c88b424a2f51751706c078811b5927c11c2d7d22b720678470d06caf86cad8ac"


def check_routes(interfaces, ipv4, ipv6):
    if (
        interfaces != [(1, "lo")]
        or len(ipv4.splitlines()) != 1
        or any(line.split()[-1] != "lo" for line in ipv6.splitlines())
    ):
        raise RuntimeError("Expected an isolated network with loopback only")


def verify_file(path, expected):
    with path.open("rb") as file:
        if hashlib.file_digest(file, "sha256").hexdigest() != expected:
            raise ValueError(f"Unexpected file: {path.name}")


def ready(server):
    import httpx

    with httpx.Client(base_url="http://127.0.0.1:8032", trust_env=False) as client:
        for _ in range(120):
            if server.poll() is not None:
                raise RuntimeError("llama-server exited")
            try:
                if client.get("/health").json().get("status") == "ok":
                    models = client.get("/v1/models").raise_for_status().json()["data"]
                    if [model["id"] for model in models] != ["qwen3-1.7b"]:
                        raise RuntimeError("Unexpected model alias")
                    return
            except httpx.HTTPError:
                pass
            time.sleep(0.5)
    raise TimeoutError("llama-server not ready")


def check_baseline():
    # The old runner accepts an empty folder as a fresh start. Require the original
    # manifest and compare every published pair before it can issue a request.
    snapshot = runpy.run_path("/snapshot.py")
    archived = Path("reports") / snapshot["FILENAME"]
    local = Path("/tmp") / archived.name
    shutil.copyfile(archived, local)
    dataset = Path("xquad.zh.json")
    _, meta, _ = snapshot["frozen_inputs"](dataset, local)
    if snapshot["load"](Path("artifacts/manifest.json")) != meta:
        raise ValueError("Expected the original full holdout directory")
    snapshot["collect"](dataset, Path("artifacts"), local)


def isolated():
    """Only launched inside bubblewrap. Check isolation before importing the ML runtime."""
    check_routes(
        socket.if_nameindex(),
        Path("/proc/net/route").read_text(),
        Path("/proc/net/ipv6_route").read_text(),
    )
    import onnxruntime as ort

    ort.disable_telemetry_events()
    print(f"Loopback only. ONNX Runtime {ort.__version__} telemetry disabled.", flush=True)
    module = sys.argv.pop(1)
    if module == "pairs":
        check_baseline()
    if module != "sufficiency":
        from yanji.semantic import encoder

        if encoder()(["检索验证"]).shape != (1, 512):
            raise RuntimeError("BGE preflight failed")
    verify_file(Path("/model/qwen.gguf"), WEIGHTS)
    verify_file(Path("/model/llama.tar.gz"), SERVER)
    if module == "probe":
        print("BGE, Qwen and llama.cpp files verified. No server started.")
        return
    with tarfile.open("/model/llama.tar.gz") as archive:
        archive.extractall("/tmp", filter="data")
    command = (
        "/tmp/llama-b13721/llama-server -m /model/qwen.gguf -a qwen3-1.7b "
        "--host 127.0.0.1 --port 8032 -t 2 -tb 2 -np 1 -c 8192 --jinja "
        '--reasoning off --chat-template-kwargs {"enable_thinking":false} '
        "--cache-ram 128 --no-webui"
    ).split()
    with subprocess.Popen(command, stdout=sys.stderr) as server:
        try:
            ready(server)
            runpy.run_module("scripts." + module, run_name="__main__", alter_sys=True)
        finally:
            server.terminate()


def main():
    import fcntl

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--engine", type=Path, default=ROOT, help="trusted clean Git worktree")
    parser.add_argument("--out", help="one directory name below artifacts/")
    parser.add_argument(
        "module",
        choices=[
            "probe",
            "trials",
            "field_trials",
            "qualifiers",
            "phrasing",
            "pairs",
            "sufficiency",
        ],
    )
    parser.add_argument("args", nargs=argparse.REMAINDER, help="arguments for the chosen module")
    args = parser.parse_args()
    data = ROOT / "artifacts"
    if sys.prefix == sys.base_prefix:
        parser.error("Use a Python 3.12 virtual environment")
    # Mount only the benchmark inputs. No host sockets, proxy environment or credentials.
    command = (
        "bwrap --unshare-net --unshare-pid --unshare-ipc --new-session --die-with-parent "
        "--cap-drop ALL --clearenv --proc /proc --dev /dev --tmpfs /tmp --symlink usr/bin /bin "
        "--symlink usr/lib /lib --symlink usr/lib64 /lib64 "
        "--setenv PATH /venv/bin:/usr/bin:/bin --setenv HOME /tmp --setenv LANG C.UTF-8 "
        "--setenv YANJI_EMBEDDINGS /bge --setenv HF_HUB_OFFLINE 1 --setenv HF_HUB_DISABLE_TELEMETRY 1"
    ).split()
    for path in ("/usr", "/etc/ld.so.cache", "/etc/localtime", "/sys/devices/system/cpu"):
        command.extend(["--ro-bind", path, path])
    if not Path(sys.base_prefix).is_relative_to("/usr"):
        command.extend(["--ro-bind", sys.base_prefix, sys.base_prefix])
    for name in ("scripts", "yanji", "sources.json"):
        command.extend(["--ro-bind", str(args.engine.resolve() / name), "/work/" + name])
    command.extend(["--ro-bind", sys.prefix, "/venv"])
    command.extend(["--ro-bind", str(Path(__file__).resolve()), "/offline.py"])
    command.extend(["--ro-bind", str(data / "model"), "/model"])
    command.extend(["--ro-bind", str(data / "bge"), "/bge"])
    if args.module == "pairs":
        if args.args != ["--split", "holdout"]:
            parser.error("Only the pinned --split holdout resume is supported")
        command.extend(["--ro-bind", str(ROOT / "scripts/pair_snapshot.py"), "/snapshot.py"])
    if args.module in ("pairs", "sufficiency"):
        command.extend(["--ro-bind", str(data / "xquad.zh.json"), "/work/xquad.zh.json"])
        args.args.insert(0, "xquad.zh.json")
        command.extend(["--ro-bind", str(ROOT / "reports"), "/work/reports"])
    if args.module != "probe":
        if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]*", args.out or ""):
            parser.error("Pass --out NAME before the module")
        out = data / args.out
        if out.is_symlink() or data.is_symlink():
            parser.error("Expected a local artifacts directory")
        out.mkdir(exist_ok=True)
        command.extend(["--bind", str(out), "/work/artifacts"])
        if args.module in ("pairs", "trials", "field_trials", "qualifiers"):
            args.args.extend(["--output", "artifacts", "--resume"])
        elif args.module == "phrasing":
            args.args.extend(["--output", "artifacts"])
    command.extend(
        [
            "--chdir",
            "/work",
            "--",
            "/venv/bin/python",
            "-B",
            "-u",
            "-c",
            "import runpy; runpy.run_path('/offline.py')['isolated']()",
            args.module,
            *args.args,
        ]
    )
    # Serialize all offline model jobs using the same artifacts directory.
    fd = os.open(data, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        raise SystemExit(subprocess.call(command))
    finally:
        os.close(fd)


if __name__ == "__main__":
    main()
