"""Bounded DeepSeek JSON calls for a single, explicitly enabled investigation."""

import json
import re

import httpx
from pydantic import SecretStr

from yanji.contracts import Transient, Unavailable, decode_object

from . import responses
from .engine import SYSTEM, ModelError

MODEL_IDS = ("deepseek-flash", "deepseek-v4-pro")
ENDPOINT = "https://api.deepseek.com/chat/completions"


class DeepSeekError(ModelError):
    """Messages may be shown directly to users. Never include provider bodies or headers."""


class InvalidOutput(DeepSeekError):
    """Recoverable syntax or shape error. Never return raw model text."""


def _decode(content, schema):
    # Only remove a wrapper covering the entire message. Never accept a prefix
    # of multiple actions, or repair an unknown citation by guessing a line.
    text = content.strip()
    fence = re.fullmatch(r"`{3}(?:json)?\s*(.*?)\s*`{3}", text, re.I | re.S)
    if fence:
        text = fence[1]
    try:
        result = json.loads(text, object_pairs_hook=_unique_object)
    except json.JSONDecodeError:
        raise InvalidOutput("模型未返回单个完整的 JSON 对象。") from None
    if isinstance(result, dict) and "findings" in schema["properties"]:
        items = result.get("findings")
        for item in items if isinstance(items, list) else []:
            refs = item.get("citations") if isinstance(item, dict) else None
            if isinstance(refs, list) and all(isinstance(x, str) for x in refs):
                item["citations"] = list(dict.fromkeys(refs))
    if not responses.matches(result, schema):
        raise InvalidOutput("模型字段或引用超出允许范围。")
    return result


def _example(schema, index=0):
    """Use the actual investigation fields rather than an unrelated JSON example."""
    match schema["type"]:
        case "object":
            return {k: _example(v, index) for k, v in schema["properties"].items()}
        case "array":
            count = min(schema.get("maxItems", 1), max(1, schema.get("minItems", 0)))
            return [_example(schema["items"], i) for i in range(count)]
        case "string":
            if "enum" in schema:
                values = schema["enum"]
                return values[index % len(values)]
            return f"S{index + 1}" if "pattern" in schema else "示例文本"
        case _:
            raise DeepSeekError("调查请求的字段类型不受支持。")


def _unique_object(pairs):
    value = dict(pairs)
    if len(value) != len(pairs):
        raise DeepSeekError("DeepSeek 回答含有重复字段。")
    return value


def build_payload(model: str, prompt: str, schema: dict, limit: int) -> dict:
    """Shared by the local disclosure preview and the actual request. No credentials."""
    if model not in MODEL_IDS:
        raise DeepSeekError("请选择支持的 DeepSeek 模型。")
    if type(limit) is not int or limit <= 0 or not isinstance(prompt, str):
        raise DeepSeekError("调查请求的输入或输出上限无效。")
    try:
        if schema["type"] != "object":
            raise DeepSeekError("调查请求需要 JSON 对象。")
        shape = json.dumps(schema, ensure_ascii=False, separators=(",", ":"))
        example = json.dumps(_example(schema), ensure_ascii=False, separators=(",", ":"))
    except (KeyError, ValueError, TypeError, ZeroDivisionError, RecursionError):
        raise DeepSeekError("调查请求的字段定义无效。") from None
    system = (
        f"{SYSTEM}\n只返回符合以下 JSON Schema 的 JSON 对象，不输出思考过程或代码围栏。"
        f"\nJSON Schema：{shape}\n格式示例（仅展示结构，内容和编号不能作为证据）：{example}"
    )
    if "tool" in schema["properties"]:
        system += (
            "\n本轮只选一个工具，仅输出一个对象。不要模拟工具结果，不要输出下一步。"
            "tool 必须逐字复制枚举值。purpose 限 25 字。写完右花括号立即停止。"
        )
    if "findings" in schema["properties"]:
        system += (
            "\n输出一个简短对象。answer 不超过 220 字。每条 finding 只解释一个事实，"
            "citations 仅选 1 到 3 行最直接的证据，最多 5 行，禁止整段照抄行号。"
            "分别引用每个判断条件、实际操作和失败分支，检查否定与异常范围。"
            "所有字段使用标准 JSON 双引号，正文中避免使用英文双引号。"
        )
    return {
        "model": model,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
        "thinking": {"type": "disabled"},
        "response_format": {"type": "json_object"},
        "max_tokens": limit,
        "temperature": 0.2,
        "stream": False,
    }


def prompt_size(payload: dict) -> int:
    """UTF-8 byte count of both message bodies, including schema and example."""
    try:
        return sum(len(m["content"].encode("utf-8")) for m in payload["messages"])
    except (UnicodeError, KeyError, TypeError, AttributeError):
        raise DeepSeekError("调查请求的文本格式无效。") from None


_STATUS_MESSAGES = {
    400: "DeepSeek 未接受本次请求，请检查模型和材料长度。",
    401: "DeepSeek 认证失败，请检查服务端密钥。",
    402: "DeepSeek 账户余额不足。",
    403: "DeepSeek 拒绝访问，请检查账户权限。",
    429: "DeepSeek 请求频率过高，请稍后再试。",
}


class DeepSeekReader:
    def __init__(
        self,
        model: str,
        *,
        key: str,
        max_calls: int = 6,
        max_prompt_bytes: int = 100000,
        max_output_tokens: int = 6000,
    ):
        if model not in MODEL_IDS:
            raise DeepSeekError("请选择支持的 DeepSeek 模型。")
        if not isinstance(key, str) or not re.fullmatch(r"[!-~]+", key):
            raise DeepSeekError("请在服务端配置有效的 DeepSeek 密钥。")
        if any(
            type(n) is not int or n < 0 for n in (max_calls, max_prompt_bytes, max_output_tokens)
        ):
            raise DeepSeekError("调查请求预算无效。")
        self.name = model
        self._key = SecretStr(key)
        self._max_calls = max_calls
        self._max_prompt_bytes = max_prompt_bytes
        self._remaining_output = max_output_tokens
        self.calls = self.prompt_bytes = self.input_tokens = self.output_tokens = 0

    @property
    def tokens(self) -> int:
        return self.input_tokens + self.output_tokens

    def generate(self, prompt: str, schema: dict, limit: int) -> dict:
        payload = build_payload(self.name, prompt, schema, limit)
        size = prompt_size(payload)
        if self.calls >= self._max_calls:
            raise DeepSeekError("本次调查的云端调用次数已达上限。")
        if self.prompt_bytes + size > self._max_prompt_bytes:
            raise DeepSeekError("本次调查超出云端输入字节预算。")
        if limit > self._remaining_output:
            raise DeepSeekError("本次调查超出云端输出 Token 预算。")

        # Reserve before sending. A timeout does not prove that generation stopped.
        self.calls += 1
        self.prompt_bytes += size
        self._remaining_output -= limit
        try:
            raw = responses.post(
                ENDPOINT, payload, self._key.get_secret_value(), timeout=90, connect_timeout=10
            )
            data = decode_object(raw)
            used_in, used_out = responses.token_parts(data.get("usage"), limit)
            self.input_tokens += used_in
            self.output_tokens += used_out
            self._remaining_output += limit - used_out
            content = responses.completion(data)
            if content is None:
                raise InvalidOutput("模型输出达到长度上限，已丢弃不完整内容。")
            result = _decode(content, schema)
            # Check decoded strings (including JSON escapes) before persisting any answer.
            encoded = json.dumps(result, ensure_ascii=False).encode("utf-8")
            if self._key.get_secret_value().encode() in encoded:
                raise DeepSeekError("DeepSeek 回答包含敏感信息，已丢弃。")
            return result
        except responses.StatusError as exc:
            message = _STATUS_MESSAGES.get(exc.code, "DeepSeek 服务未正常响应。")
            raise DeepSeekError(message) from None
        except (Transient, Unavailable) as exc:
            raise DeepSeekError(str(exc)) from None
        except responses.Refused:
            raise DeepSeekError("模型拒绝本轮请求，已停止调查。") from None
        except httpx.TimeoutException:
            raise DeepSeekError("DeepSeek 请求超时，已停止本次调用。") from None
        except (httpx.HTTPError, OSError):
            raise DeepSeekError("无法连接 DeepSeek，请检查网络。") from None
        except (KeyError, IndexError, TypeError, ValueError, RecursionError, re.error):
            raise DeepSeekError("DeepSeek 返回的数据格式无效。") from None
