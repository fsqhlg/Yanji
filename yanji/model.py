"""OpenAI-compatible native tool calls. No credentials or hidden reasoning in snapshots."""

import os
from dataclasses import dataclass

from .context import build_context as build_context
from .contracts import (
    MAX_TOKENS,
    Rejected,
    Unavailable,
    compact,
    decode_object,
    request_estimate,
    token_total,
)
from .network import request_bytes


def _refused(choice):
    if not isinstance(choice, dict):
        return False
    message = choice.get("message")
    return choice.get("finish_reason") == "content_filter" or (
        isinstance(message, dict) and bool(message.get("refusal"))
    )


def _proposal(choices):
    # An explicit refusal stops automatic retries even in an ambiguous envelope.
    if isinstance(choices, list) and any(_refused(c) for c in choices):
        raise Unavailable("模型已拒绝本轮请求，未执行工具，已停止自动重试")
    if not isinstance(choices, list) or len(choices) != 1:
        raise Rejected("每轮只能返回一条模型选择")
    choice = choices[0]
    # Older compatible servers omit these fields. Explicitly incomplete,
    # blocked, or non-function replies can never authorize execution.
    if choice.get("finish_reason", "stop") not in ("tool_calls", "stop"):
        raise Rejected("模型未完整返回工具调用，请缩短参数后重试")
    message = choice["message"]
    if message.get("role", "assistant") != "assistant":
        raise Rejected("未收到可执行的助手提议")
    if message.get("function_call") is not None:
        raise Rejected("只接受 tool_calls，请勿同时提供旧式函数调用")
    calls = message["tool_calls"]
    if not isinstance(calls, list) or len(calls) != 1:
        raise Rejected("每轮只能调用一个工具")
    if calls[0].get("type", "function") != "function":
        raise Rejected("仅接受函数形式的工具调用")
    call = calls[0]["function"]
    if not isinstance(call["name"], str) or not isinstance(call["arguments"], str):
        raise ValueError("malformed function")
    args = decode_object(call["arguments"])
    # Reject invalid Unicode before it reaches SQLite, logs or the UI.
    compact([call["name"], args]).encode("utf-8")
    return call["name"], args


def _meter(metrics, cost):
    """Only a coherent nonzero breakdown can replace a reservation."""
    if not isinstance(cost, dict):
        return
    prompt, completion, total = (
        cost.get(k) for k in ("prompt_tokens", "completion_tokens", "total_tokens")
    )
    charge = metrics["usage"]
    valid = [n for n in (prompt, completion) if type(n) is int and 0 <= n < 10**7]
    if len(valid) < 2:
        # A single reported component is a lower bound, not a full receipt.
        lower = sum(valid)
        if lower:
            metrics["reported_minimum"] = lower
            charge["estimated"] = max(charge["estimated"], lower)
        if type(total) is int and 0 <= total < 2 * 10**7:
            metrics["reported_total"] = total
            charge["estimated"] = max(charge["estimated"], total)
            if total < lower:
                raise Unavailable("模型用量总数低于已知分项，已保守估算并停止执行")
        return
    parts = prompt + completion
    if type(total) is int and 0 <= total < 2 * 10**7 and total != parts:
        metrics["reported_total"] = total
        metrics["reported_parts"] = parts
        charge["estimated"] = max(charge["estimated"], total, parts)
        raise Unavailable("模型用量总数与分项不符，已保守估算并停止执行")
    if parts:
        charge.update(input=prompt, output=completion, estimated=0)


@dataclass(frozen=True)
class Model:
    name: str
    url: str
    local: bool
    transport: object = None

    @classmethod
    def configured(cls):
        # Endpoint selection is operator-only: no client-supplied URL or forwarded keys.
        if os.getenv("YANJI_LOCAL_MODEL") == "1":
            return cls(
                os.getenv("RESEARCH_MODEL", "qwen3-1.7b"),
                "http://127.0.0.1:8032/v1/chat/completions",
                True,
            )
        if os.getenv("RESEARCH_API_KEY"):
            return cls(
                os.getenv("RESEARCH_MODEL", "gpt-4.1-mini"),
                "https://api.openai.com/v1/chat/completions",
                False,
            )
        return None

    @property
    def identity(self):
        return ("local/" if self.local else "openai/") + self.name

    def call(self, s, metrics, *, reserve=None):
        if s["model_id"] != self.identity:
            raise Unavailable("任务绑定的模型已变更，请恢复原配置或重新创建任务")
        payload, ctx = build_context(s)
        metrics["context"] = ctx
        # Conservative admission bound for byte-level BPE. Provider usage supersedes this estimate.
        estimate = request_estimate(ctx["bytes"])
        remaining = s.get("token_budget", MAX_TOKENS) - token_total(s["usage"])
        if estimate > remaining:
            metrics["required_tokens"] = estimate
            raise BudgetReached
        headers = {"Accept-Encoding": "identity"}
        if not self.local:
            key = os.getenv("RESEARCH_API_KEY")
            if not key:
                raise Unavailable("未设置模型密钥")
            headers["Authorization"] = "Bearer " + key
        if reserve is not None and not reserve(estimate):
            raise Unavailable("任务状态已改变，本次请求未发出")
        metrics["usage"] = {"input": 0, "output": 0, "estimated": estimate, "calls": 1}
        if self.local:
            payload.update(temperature=0, seed=42)
        data = request_bytes(
            self.url,
            headers=headers,
            json={**payload, "model": self.name},
            timeout=120 if self.local else 40,
            # A missing NO_PROXY entry must never send local documents to an HTTP proxy.
            trust_env=not self.local,
            transport=self.transport,
        )
        try:
            response = decode_object(data)
            cost = response.get("usage") or {}
            _meter(metrics, cost)
            if response.get("error") is not None:
                raise Unavailable("模型服务返回错误，未执行工具，已停止自动重试")
            proposal = _proposal(response["choices"])
            if token_total(metrics["usage"]) > remaining:
                raise BudgetReached
            return proposal
        except Rejected:
            raise
        except (KeyError, IndexError, TypeError, AttributeError, ValueError, RecursionError):
            raise Rejected("缺少有效的函数调用，请按工具签名重试") from None


class BudgetReached(Exception):
    pass
