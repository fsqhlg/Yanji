"""Real child-process exits and concurrent workers against disposable SQLite files."""

import argparse
import json
import multiprocessing as mp
import os
import tempfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path

import httpx

from scripts.audit import inspect
from yanji.contracts import Study
from yanji.model import Model
from yanji.report import bundle
from yanji.runner import Runner
from yanji.store import LEASE, Store

CTX = mp.get_context("spawn")
TOPIC = "长任务中断后怎样恢复？"
START = 1_800_000_000
CUT = 87


class InterruptStore(Store):
    """Interrupt between the checkpoint UPDATE and event INSERT in the same transaction."""

    @contextmanager
    def connection(self, write=False):
        with super().connection(write) as db:
            if write:
                db.create_function("interrupt_test", 0, lambda: os._exit(CUT))
                db.execute("""CREATE TEMP TRIGGER inject AFTER UPDATE OF data ON runs
                            BEGIN SELECT interrupt_test(); END""")
            yield db


def provider(path, cut=False):
    def respond(_request):
        with path.open("a") as f:
            print("received", file=f, flush=True)
            os.fsync(f.fileno())
        if cut:
            os._exit(CUT)
        call = {"name": "plan", "arguments": json.dumps({"questions": ["恢复"]})}
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"tool_calls": [{"function": call}]}}],
                "usage": {"prompt_tokens": 90, "completion_tokens": 12},
            },
        )

    return Model(
        "fixture", "http://127.0.0.1:8032/v1/chat/completions", True, httpx.MockTransport(respond)
    )


def exit_during(path, point):
    dbtype = InterruptStore if point == "transaction" else Store
    db = dbtype(path, clock=lambda: START)
    model = provider(path.with_suffix(".receipts"), cut=True) if point == "dispatch" else None
    Runner(db, model).cycle()


def crash(tmp, point):
    path = tmp / (point + ".db")
    db = Store(path, clock=lambda: START)
    paid = point == "dispatch"
    spec = Study(topic=TOPIC, model=paid)
    job = db.create(spec, "local/fixture" if paid else "offline", run=True)
    child = CTX.Process(target=exit_during, args=(path, point))
    child.start()
    child.join(25)
    if child.is_alive():
        child.terminate()
        child.join()
        raise TimeoutError("fault injection timed out")
    if child.exitcode != CUT:
        raise RuntimeError("did not reach fault injection point")
    row = db.get(job)
    if row["step"] or row["version"] != 1 or len(row["events"]) != 1:
        raise RuntimeError("observed partial commit")
    # Fast-forward the durable lease timestamp. The database and process loss are real.
    recovered = Store(path, clock=lambda: START + LEASE + 1)
    if paid:
        receipts = path.with_suffix(".receipts")
        Runner(recovered, provider(receipts)).cycle()
        state = recovered.get(job)
        requests = len(receipts.read_text().splitlines())
        decisions = sum(e["kind"] == "decision" for e in state["events"])
        if (
            requests != 2
            or decisions != 1
            or state["usage"]["calls"] != 2
            or state["usage"]["estimated"] <= 0
            or state["usage"]["input"] != 90
        ):
            raise RuntimeError("lost or duplicated receipt")
        return {
            "simulated_provider_requests": requests,
            "accepted_decisions": decisions,
            "unconfirmed_reservations": sum(bool(e.get("unconfirmed")) for e in state["events"]),
        }
    runner = Runner(recovered)
    while runner.cycle():
        pass
    state = recovered.get(job, internal=True)
    events = recovered.events(job, 0)
    if state["status"] != "done" or inspect(bundle(state, events)):
        raise RuntimeError("audit failed after process exit")
    return {"uncommitted_step_visible": False, "finished": True, "audit_passed": True}


def consume(path):
    runner = Runner(Store(path))
    n = 0
    while runner.cycle():
        n += 1
    return n


def concurrency(tmp):
    path = tmp / "workers.db"
    db = Store(path)
    spec = Study(topic=TOPIC)
    # All submitters use one key. Pending jobs are then shared by independent processes.
    with ThreadPoolExecutor(8) as pool:
        ids = set(pool.map(lambda _: db.create(spec, key="duplicate", run=True), range(128)))
    if len(ids) != 1:
        raise RuntimeError("duplicate jobs")
    for i in range(63):
        ids.add(db.create(spec, key=str(i), run=True))
    with CTX.Pool(4) as pool:
        completed = pool.map(consume, [path] * 4)
    audits = 0
    reports = set()
    for job in ids:
        state = db.get(job, internal=True)
        records = db.events(job, 0)
        if state["status"] != "done" or inspect(bundle(state, records)):
            raise RuntimeError("incomplete or inconsistent run")
        receipts = [e["binding"] for e in records if e["kind"] == "tool"]
        if len(receipts) != len(set(receipts)) or len(receipts) != state["step"]:
            raise RuntimeError("duplicated tool result")
        audits += 1
        reports.add(state["report"])
    if len(reports) != 1:
        raise RuntimeError("deterministic runs diverged")
    return {
        "workers": 4,
        "submitter_threads": 8,
        "same_key_submissions": 128,
        "same_key_runs": 1,
        "completed_jobs": len(ids),
        "audits_passed": audits,
        "leases": sum(completed),
        "distinct_reports_for_same_input": len(reports),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as directory:
        tmp = Path(directory)
        output = {
            "transaction_exit": crash(tmp, "transaction"),
            "exit_after_external_receipt": crash(tmp, "dispatch"),
            "concurrent_execution": concurrency(tmp),
        }
    text = json.dumps(output, indent=2) + "\n"
    if args.output:
        args.output.write_text(text, "utf-8")
    print(text)


if __name__ == "__main__":
    main()
