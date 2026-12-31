"""Each lease does at most one model request OR one tool call, never both."""

import copy
import logging
import random
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from functools import partial

from . import agent, grounding, network
from .contracts import Rejected, Transient, Unavailable, fingerprint
from .model import BudgetReached
from .store import ATTEMPTS, DispatchDeferred, event, request_permission
from .windows import matches_request

log = logging.getLogger("yanji.runner")


def settle(s):
    reason = agent.limit(s) if s["phase"] != "done" else ""
    if reason:
        agent.evidence_report(s, reason)
    if s["phase"] == "done":
        s["status"] = "done"
    elif s["status"] == "once":
        s["status"] = "paused"


class Runner:
    def __init__(self, store, model=None, search=network.search):
        self.store = store
        self.model = model
        self.search = search

    @contextmanager
    def _heartbeat(self, s, token):
        """Keep long I/O alive, but allow another worker to recover a crashed process."""
        if not (
            s["model"] or s["hybrid"] or (s["pending"] and agent.network_call(s, s["pending"]))
        ):
            yield
            return
        stop = threading.Event()

        def pulse():
            deadline = time.monotonic() + 180
            while not stop.wait(self.store.lease_seconds / 3):
                if time.monotonic() > deadline or not self.store.renew(s["id"], token):
                    return

        heart = threading.Thread(target=pulse, daemon=True, name="yanji-lease")
        heart.start()
        try:
            yield
        finally:
            stop.set()
            heart.join()

    def _decide(self, s, metrics, token):
        reason = agent.limit(s)
        if reason:
            agent.evidence_report(s, reason)
            settle(s)
            return event("limit", reason)
        repair = agent.recovery_query(s)
        if (
            s["invalid"]
            and s["queries"]
            and not s["candidates"]
            and s["source"] in ("notes", "library")
            and not repair
            and agent.available(s) == ["search"]
        ):
            agent.evidence_report(s, "未找到相关资料")
            settle(s)
            return event("abstain", "检索未命中且无可用的补搜短语")
        if repair:
            choice = "search", {"query": repair}
        elif s["model"]:
            if not self.model:
                raise Unavailable("绑定的模型不可用，请检查服务端设置")
            choice = self.model.call(
                s, metrics, reserve=partial(self.store.reserve_model, s["id"], token)
            )
        else:
            choice = agent.local_decision(s)
        if not choice:
            agent.evidence_report(s, "证据不足")
            settle(s)
            return event("abstain", "没有足够的可用来源，停止研究")
        name, args = choice
        call = agent.validate(s, name, args, visible=metrics.get("context", {}).get("spans"))
        guard = None
        if s["model"] and name == "finish":
            guard = grounding.check_claims(
                s["source"],
                s["topic"],
                s["evidence"],
                call["args"]["claims"],
                visible=metrics.get("context", {}).get("spans"),
                candidates=s["candidates"],
            )
            if guard:
                # A proposal never becomes a finding until the host accepts it. If another
                # candidate is available, give the next observation a chance to resolve it.
                if "read" in agent.available(s):
                    name, args = "read", {"id": agent.unread(s)[0]["id"]}
                else:
                    name, args = "abstain", {"reason": guard["reason"]}
                call = agent.validate(s, name, args)
                call["guard"] = guard
                metrics["guard"] = {**guard, "proposed": "finish"}
        # The same validated arguments are checkpointed before I/O, displayed and reused.
        call.update(
            resume=s["status"],
            binding=fingerprint([s["id"], s["step"], s["source"], name, call["args"]]),
        )
        s["pending"] = call
        s["phase"] = "act"
        if agent.network_call(s, call):
            request_permission(s, self.store.clock())
            return event(
                "approval",
                "联网检索等待确认",
                tool=name,
                args=call["args"],
                binding=call["binding"],
            )
        return event(
            "decision",
            guard["detail"]
            if guard
            else (
                "检索受阻，用原问题中的短语补搜"
                if repair
                else ("模型选择工具" if s["model"] else "本地策略选择工具")
            ),
            tool=name,
            args=call["args"],
            binding=call["binding"],
        )

    def _act(self, s, metrics, token):
        p = s["pending"]
        name, args = p["name"], p["args"]
        expected = fingerprint([s["id"], s["step"], s["source"], name, args])
        if expected != p["binding"]:
            raise Unavailable("待执行参数发生变化，已拒绝执行")
        spans = None
        if name == "finish" and s["model"]:
            # Reuse the committed decision, even after a restart or a budget change.
            records = self.store.events(s["id"], 0)
            decision = next(
                (e for e in reversed(records) if e["kind"] in ("tool", "approval", "decision")),
                None,
            )
            if not decision or decision["kind"] != "decision" or decision["binding"] != expected:
                raise Unavailable("未找到匹配的归纳决策，已停止执行")
            ctx = decision.get("context", {})
            spans = ctx.get("spans")
            if "evidence_digest" in ctx:
                if not matches_request(ctx, s["evidence"]):
                    raise Unavailable("归纳请求与保存的证据窗口不一致，已停止执行")
                metrics["evidence_digest"] = ctx["evidence_digest"]
            if grounding.check_claims(
                s["source"],
                s["topic"],
                s["evidence"],
                args["claims"],
                visible=spans,
                candidates=s["candidates"],
            ):
                raise Rejected("已保存提议缺少完整的限定依据，请重新核对。")
        agent.validate(s, name, args, visible=spans)
        external = None
        if name == "recall":
            external = self.store.resolve_memories(s)
            metrics["eligible"] = len(external)
        if agent.network_call(s, p):
            # Approval alone does not authorize a cancelled or superseded worker.
            # Recheck the lease immediately before dispatch, not just at commit.
            if not self.store.renew(s["id"], token) or not self.store.reserve_search(
                s["id"], token
            ):
                raise Unavailable("任务已停止或执行权已转移，本次检索未发出")
            if not p.get("approved") or self.store.clock() >= p["expires"]:
                request_permission(s, self.store.clock())
                return event(
                    "approval", "授权已过期，请重新核对", tool=name, args=args, binding=expected
                )
            metrics["transport"] = (
                "MCP" if self.search.__module__ == "yanji.mcp_client" else "HTTPS"
            )
            external = self.search(s["source"], args["query"])
            metrics["results"] = len(external)
        message = agent.apply(s, p, external)
        settle(s)
        return event("tool", message, tool=name, args=args, binding=expected)

    def cycle(self):
        claim = self.store.claim()
        if not claim:
            return False
        original, token, attempt = claim
        s = copy.deepcopy(original)
        start = time.monotonic()
        metrics = {"attempt": attempt, "phase": s["phase"]}
        retry = False
        s["due"] = 0
        try:
            with self._heartbeat(s, token):
                if s["phase"] == "decide":
                    info = self._decide(s, metrics, token)
                else:
                    info = self._act(s, metrics, token)
        except DispatchDeferred:
            return True  # the reservation already checkpointed the wait and released the lease
        except Rejected as exc:
            # A protocol error is a new observation, not a blind network retry.
            s = original
            agent.observe(s, "rejected", str(exc), rejected=True)
            settle(s)
            info = event("rejected", str(exc))
        except BudgetReached:
            reason = "模型回执超出剩余用量" if "usage" in metrics else "剩余用量不足"
            agent.evidence_report(s, reason + "，保留原文")
            settle(s)
            info = event("limit", s["end_reason"])
        except Transient as exc:
            s = original
            if attempt < ATTEMPTS and exc.delay <= 600:
                retry = True
                delay = max(exc.delay, 2 ** (attempt - 1) + random.random())
                s["due"] = self.store.clock() + delay
                info = event("retry", str(exc), delay=round(delay, 2))
            else:
                s.update(status="failed", error=str(exc))
                info = event("failure", s["error"])
            if exc.delay and (s["phase"] == "act" or "usage" in metrics):
                info["not_before"] = self.store.clock() + exc.delay
        except Unavailable as exc:
            s = original
            s.update(status="failed", error=str(exc))
            info = event("failure", s["error"])
        except Exception as exc:
            # Don't echo model payloads or provider exceptions into the API.
            log.error("job=%s exception=%s", s["id"], type(exc).__name__)
            s = original
            s.update(status="failed", error="执行异常，保留上一检查点")
            info = event("failure", s["error"])
        for k, v in metrics.get("usage", {}).items():
            s["usage"][k] += v
        elapsed = round(1000 * (time.monotonic() - start), 2)
        self.store.commit(s, token, {**metrics, **info, "ms": elapsed}, retry=retry)
        return True


class Workers:
    def __init__(self, runner, count=2):
        self.runner = runner
        self.count = count
        self.stop = threading.Event()
        self.wake = threading.Event()

    def _loop(self):
        while not self.stop.is_set():
            try:
                if self.runner.cycle():
                    continue
            except Exception:
                log.exception("worker scheduling error")
            self.wake.wait(0.5)
            self.wake.clear()

    def start(self):
        self.stop.clear()
        self.pool = ThreadPoolExecutor(self.count, thread_name_prefix="yanji")
        for _ in range(self.count):
            self.pool.submit(self._loop)

    def close(self):
        self.stop.set()
        self.wake.set()
        self.pool.shutdown()
