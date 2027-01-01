"""Shared checks for the JSON-only project readers, before tool or report handling."""

import re

from yanji.network import request_bytes


class StatusError(Exception):
    """Keep status-specific handling without reading a provider error body."""

    def __init__(self, code):
        self.code = code
        super().__init__(code)


def _status(response):
    if response.status_code != 200:
        raise StatusError(response.status_code)


def post(url, payload, key, *, timeout, connect_timeout=None):
    headers = {"Accept-Encoding": "identity"}
    if key:
        headers["Authorization"] = "Bearer " + key
    return request_bytes(
        url,
        json=payload,
        headers=headers,
        timeout=timeout,
        connect_timeout=connect_timeout,
        validate_status=_status,
        trust_env=False,
    )


class Refused(ValueError):
    """A refusal must not become a recoverable syntax error or trigger a local tool."""


def _count(value):
    return type(value) is int and 0 <= value < 10**7


def token_parts(usage, limit):
    if not isinstance(usage, dict):
        raise ValueError("missing usage")
    prompt, output = usage.get("prompt_tokens"), usage.get("completion_tokens")
    if not _count(prompt) or not _count(output) or output > limit:
        raise ValueError("invalid token counts")
    if "total_tokens" in usage:
        total = usage["total_tokens"]
        if type(total) is not int or total != prompt + output:
            raise ValueError("inconsistent token counts")
    return prompt, output


def local_tokens(usage, limit):
    # Some compatible local servers only provide a total. Never invent a split.
    if isinstance(usage, dict) and not {"prompt_tokens", "completion_tokens"} & usage.keys():
        total = usage.get("total_tokens")
        if _count(total):
            return total
    return sum(token_parts(usage, limit))


def completion(data, *, local=False):
    """Return text, or None for a single truncated response. Reject mixed proposals."""
    choices = data.get("choices")
    if not isinstance(choices, list) or len(choices) != 1 or not isinstance(choices[0], dict):
        raise ValueError("expected one choice")
    choice = choices[0]
    message = choice.get("message")
    reason = choice.get("finish_reason", "stop" if local else None)
    if reason == "content_filter" or isinstance(message, dict) and message.get("refusal"):
        raise Refused
    index = choice.get("index", 0)
    if type(index) is not int or index != 0 or not isinstance(message, dict):
        raise ValueError("invalid choice")
    if (
        message.get("role", "assistant") != "assistant"
        or message.get("function_call") is not None
        or message.get("tool_calls") not in (None, [])
    ):
        raise ValueError("unexpected message")
    if reason == "length":
        return None
    content = message.get("content")
    if reason != "stop" or not isinstance(content, str) or not content.strip():
        raise ValueError("incomplete response")
    return content


def matches(value, schema):
    """Validate the JSON Schema subset produced by engine.obj, arr, options, STR and ID."""
    if "enum" in schema and value not in schema["enum"]:
        return False
    match schema["type"]:
        case "object":
            fields = schema["properties"]
            if not isinstance(value, dict) or not value.keys() >= set(schema.get("required", [])):
                return False
            if schema.get("additionalProperties") is False and value.keys() - fields.keys():
                return False
            return all(matches(value[k], fields[k]) for k in value.keys() & fields.keys())
        case "array":
            return (
                isinstance(value, list)
                and schema.get("minItems", 0) <= len(value) <= schema.get("maxItems", len(value))
                and all(matches(item, schema["items"]) for item in value)
            )
        case "string":
            return (
                isinstance(value, str)
                and schema.get("minLength", 0) <= len(value) <= schema.get("maxLength", len(value))
                and ("pattern" not in schema or re.fullmatch(schema["pattern"], value) is not None)
            )
        case _:
            return False
