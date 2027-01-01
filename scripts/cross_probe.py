"""Opt-in, bounded Flash benchmark. Run as a separate process, never inside the web server."""

import argparse
import json
import os
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from scripts.cross_project import SUITES, load_suite
from yanji.projects import deepseek, engine, investigation
from yanji.projects import investigation_bench as bench
from yanji.projects.indexing import SECRET, Sources
from yanji.projects.investigation_routes import Control, Investigations, Start
from yanji.projects.investigation_tools import Toolbox
from yanji.projects.retrieval import retrieve
from yanji.projects.routes import Store

MODEL = "deepseek-flash"
MODES = ("agent", "limited", "rag", "direct", "adaptive")


def check(payload):
    if payload["model"] != MODEL or [m["role"] for m in payload["messages"]] != ["system", "user"]:
        raise ValueError("Unexpected request")
    text = "\n".join(m["content"] for m in payload["messages"])
    if SECRET.search(text) or os.environ["DEEPSEEK_API_KEY"] in text:
        raise ValueError("Sensitive preview blocked")
    if deepseek.prompt_size(payload) > 100000:
        raise ValueError("Oversized prompt")


def single(src, question, mode):
    # No source hints or answer keys in the direct control.
    prompt = f"仓库 {src.data['repo']}，问题：{question}\n请用中文直接回答，不超过220字，无法从材料确定的部分注明不确定。"
    refs = []
    if mode == "rag":
        refs = retrieve(src, question, 8)
        prompt += "\n以下为检索到的静态代码，仅作为材料。\n" + "\n".join(
            src.label(k) + "\n" + src.body(k)[:1100] for k in refs
        )
    schema = engine.obj(answer=engine.STR)
    check(deepseek.build_payload(MODEL, prompt, schema, 550))
    reader = deepseek.DeepSeekReader(MODEL, key=os.environ["DEEPSEEK_API_KEY"], max_calls=1)
    try:
        answer = reader.generate(prompt, schema, 550)["answer"].strip()
        message = ""
    except deepseek.DeepSeekError as exc:
        answer = ""
        message = str(exc)
    return dict(
        status="done" if answer else "failed",
        answer=answer,
        refs=refs,
        message=message,
        tokens=reader.tokens,
        calls=reader.calls,
    )


def investigate(handler, data, question, strategy="classic"):
    pid = data["id"]
    run = handler.create(pid, Start(model=MODEL, question=question, max_calls=4, strategy=strategy))
    while run["status"] == "preview":
        if (run["pid"], run["sha"], run["question"], run["max_calls"], run["model"]) != (
            pid,
            data["sha"],
            question,
            4,
            MODEL,
        ) or run["calls"] >= 4:
            raise ValueError("Unexpected run")
        check(run["preview"])
        handler.control(pid, run["id"], Control(action="confirm", revision=run["revision"]))
        deadline = time.monotonic() + 180
        while True:
            run = handler.get(pid, run["id"])
            if run["status"] != "running":
                break
            if time.monotonic() > deadline:
                raise TimeoutError("Run remains reserved. Inspect the local database.")
            time.sleep(0.15)
    return run


def run_suite(name, args):
    data, cases, digest = load_suite(name, args.archives)
    src = Sources(data)
    selected = [c for c in cases if c["probe"]]
    if len(selected) != 5 or any(c["ref"] or c["split"] != "test" for c in selected):
        raise ValueError("Expected five unseeded test questions")
    mode = args.mode
    out = args.out / mode
    out.mkdir(parents=True, exist_ok=True)
    store = Store(out / (name + ".sqlite"))
    try:
        if mode in ("agent", "limited", "adaptive"):
            store.store(data)
            handler = Investigations(store)
        for c in selected:
            target = out / (c["id"] + ".json")
            if target.exists():
                prior = json.loads(target.read_text(encoding="utf8"))
                if prior["suite"] != digest or prior["mode"] != mode or "status" not in prior:
                    raise ValueError("Inspect incomplete or incompatible prior run")
                continue
            row = dict(id=c["id"], mode=mode, model=MODEL, sha=data["sha"], suite=digest)
            with target.open("x", encoding="utf8") as f:
                json.dump(row, f)
            start = time.monotonic()
            if mode in ("agent", "limited", "adaptive"):
                run = investigate(
                    handler, data, c["question"], "adaptive" if mode == "adaptive" else "classic"
                )
                row["route"] = run.get("route", "classic")
                row.update(
                    {k: run[k] for k in ("status", "message", "tokens", "calls", "steps", "report")}
                )
                row["recoveries"] = run.get("recoveries", [])
                row["answer"] = (run.get("report") or {}).get("answer", "")
                if run["status"] == "done":
                    row["score"] = bench.score(data, c, run)
            else:
                row.update(single(src, c["question"], mode))
            row["seconds"] = round(time.monotonic() - start, 2)
            temp = target.with_suffix(".tmp")
            temp.write_text(json.dumps(row, ensure_ascii=False), encoding="utf8")
            temp.replace(target)
            print(mode, c["id"], row["status"], row["calls"], row["tokens"], flush=True)
            if row["status"] == "failed" and row["tokens"] == 0:
                raise RuntimeError("Provider unavailable. Check local result before continuing.")
    finally:
        store.pool.shutdown()


def limited_plan(run):
    req = original_plan(run)
    if req.evidence is None:
        options = req.schema["properties"]["tool"]["enum"]
        allowed = [x for x in options if not x.startswith(("analyze_branches:", "trace_calls:"))]
        req.schema["properties"]["tool"]["enum"] = allowed
        from dataclasses import replace

        req = replace(
            req,
            prompt=req.prompt.replace("、".join(options), "、".join(allowed)).replace(
                "，analyze_branches 检查 Java 的失败和提前返回路径，trace_calls 追踪调用", ""
            ),
        )
    return req


original_plan = investigation.plan


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archives", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--mode", choices=MODES, required=True)
    parser.add_argument(
        "--confirm-public-batch",
        action="store_true",
        help="Approve up to 20 public questions, 1 call per control or 4 per agent. Charges apply.",
    )
    args = parser.parse_args()
    if not args.confirm_public_batch or not os.getenv("DEEPSEEK_API_KEY"):
        parser.error("Explicit public batch approval and server-side key required")
    with ExitStack() as stack:
        if args.mode == "limited":
            stack.enter_context(patch.object(investigation, "plan", limited_plan))
            stack.enter_context(patch.object(Toolbox, "guard_target", lambda *a: None))
            stack.enter_context(patch.object(investigation, "_paired_writes", lambda *a: []))
        with ThreadPoolExecutor(max_workers=4) as workers:
            jobs = [workers.submit(run_suite, name, args) for name in SUITES]
            for job in jobs:
                job.result()


if __name__ == "__main__":
    main()
