"""Opt-in end-to-end probe. Only a predefined public search may leave the test service."""

import argparse
import json
from datetime import UTC, datetime
from pathlib import Path

import httpx

from scripts.audit import inspect
from scripts.service import isolated_service
from yanji import mcp_client, network
from yanji.model import Model

QUERIES = {"wiki": "检索增强生成", "arxiv": "agent memory"}


def wait(client, route):
    stream = client.get(route + "/events").raise_for_status()
    state = client.get(route).raise_for_status().json()
    ids = [int(line[4:]) for line in stream.text.splitlines() if line.startswith("id: ")]
    if ids != list(range(1, state["version"] + 1)):
        raise ValueError("incomplete SSE sequence")
    if state["status"] == "failed":
        raise RuntimeError(state["error"])
    return state


def approved_request(source, state):
    pending = state.get("pending")
    if not (
        state["status"] == "waiting"
        and state["source"] == source
        and pending
        and pending["name"] == "search"
        and pending["args"] == {"query": QUERIES[source]}
        and not pending["approved"]
        and not any(e.get("transport") for e in state["events"])
    ):
        raise RuntimeError("No matching first approval request. Nothing was authorized.")
    return {"action": "approve", "version": state["version"], "challenge": pending["challenge"]}


def probe(source, *, mcp=False, qwen=False):
    query = QUERIES[source]
    search = mcp_client.search if mcp else network.search
    model = Model("qwen3-1.7b", "http://127.0.0.1:8032/v1/chat/completions", True) if qwen else None
    with (
        isolated_service(model=model, search=search) as origin,
        httpx.Client(base_url=origin, trust_env=False, timeout=30) as client,
    ):
        job = (
            client.post(
                "/jobs?run=true",
                json={
                    "topic": query,
                    "source": source,
                    "model": qwen,
                    "expected_model": model.identity if model else None,
                },
            )
            .raise_for_status()
            .json()["id"]
        )
        route = f"/jobs/{job}"
        waiting = wait(client, route)
        cmd = approved_request(source, waiting)
        client.post(route + "/control", json=cmd).raise_for_status()
        state = wait(client, route)
        if state["status"] != "done":
            raise RuntimeError("Stopped at an unexpected step. No further approvals.")
        packet = client.get(route + "/export/json").raise_for_status().json()
        tools = [e for e in packet["events"] if e["kind"] == "tool"]
        hits = [e for e in tools if e["tool"] == "search"]
        if (
            len(hits) != 1
            or not state["evidence"]
            or not packet["verification"]["intact"]
            or inspect(packet)
        ):
            raise ValueError("No usable results or inconsistent export")
        # Do not redistribute snippets, the model response or any credentials.
        return {
            "at": datetime.now(UTC).isoformat(timespec="seconds"),
            "source": source,
            "query": query,
            "transport": hits[0]["transport"],
            "model": packet["model"],
            "waiting_version": waiting["version"],
            "approved": sum(bool(e.get("granted")) for e in packet["events"]),
            "results": hits[0]["results"],
            "steps": [e["tool"] for e in tools],
            "evidence_links": [e["url"] for e in packet["evidence"]],
            "events": packet["version"],
            "usage": packet["usage"],
            "end_reason": packet["end_reason"],
            "audit": "pass",
        }


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "--source",
        choices=QUERIES,
        required=True,
        help="wiki sends 检索增强生成, arxiv sends agent memory",
    )
    p.add_argument("--mcp", action="store_true")
    p.add_argument(
        "--qwen",
        action="store_true",
        help="let local Qwen choose the tools. Only the exact public query may be approved.",
    )
    p.add_argument("--output", type=Path)
    args = p.parse_args()
    result = probe(args.source, mcp=args.mcp, qwen=args.qwen)
    output = json.dumps(result, indent=2, ensure_ascii=False) + "\n"
    if args.output:
        args.output.write_text(output, "utf-8")
    print(output)


if __name__ == "__main__":
    main()
