"""A model may only propose one of these calls. The host owns all identifiers and URLs."""

from __future__ import annotations

import hashlib
import json
import math
from typing import Annotated, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    ValidationError,
    model_validator,
)

Question = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
Short = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
DocID = Annotated[str, StringConstraints(pattern=r"^D[1-9][0-9]?$")]
Source = Literal["library", "arxiv", "wiki", "notes"]
Skill = Literal["brief", "compare"]
MAX_STEPS = 14
MAX_READS = 5
MAX_SEARCHES = 3
MAX_CANDIDATES = 16
MAX_TOKENS = 36000
CONTEXT_BYTES = 11000
MAX_COMPLETION = 512
APPROVAL_TTL = 600


def request_estimate(context_bytes):
    """Conservative input bound, completion allowance and message framing."""
    return context_bytes + MAX_COMPLETION + 256


def token_total(usage):
    return usage["input"] + usage["output"] + usage["estimated"]


def _unique(pairs):
    # The standard decoder silently accepts the last value of a repeated key.
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate JSON key")
    return result


def _finite(text):
    number = float(text)
    if not math.isfinite(number):
        raise ValueError("non-finite JSON number")
    return number


def decode_object(raw: bytes | str) -> dict:
    """Read unambiguous model calls and portable evidence packages."""
    value = json.loads(raw, object_pairs_hook=_unique, parse_constant=_finite, parse_float=_finite)
    if not isinstance(value, dict):
        raise ValueError("expected a JSON object")
    return value


def compact(data) -> str:
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def fingerprint(data) -> str:
    return hashlib.sha256(compact(data).encode()).hexdigest()


def memory_id(doc):
    """A bookmark covers the exact text at an absolute offset in one source."""
    return fingerprint([doc["url"], doc.get("offset", 0) + doc.get("start", 0), doc["text"]])


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)


class Note(Strict):
    model_config = ConfigDict(str_strip_whitespace=False)
    title: Short
    text: str = Field(min_length=1, max_length=40000)


class Study(Strict):
    topic: Question
    source: Source = "library"
    skill: Skill = "brief"
    model: bool = False
    # Omit the original ceiling from persisted inputs so existing creation
    # keys still match retries after an upgrade.
    token_budget: int = Field(
        default=MAX_TOKENS, ge=1, le=MAX_TOKENS, exclude_if=lambda n: n == MAX_TOKENS
    )
    memory: bool = False
    hybrid: bool = False
    notes: list[Note] = Field(default_factory=list, max_length=6)

    @model_validator(mode="after")
    def match_source(self):
        if not self.model and self.token_budget != MAX_TOKENS:
            raise ValueError("仅模型任务可设置用量预算")
        if (self.source == "notes") != bool(self.notes):
            raise ValueError("自带资料模式必须上传资料，其他模式不接收文件")
        if any(not n.text.strip() or "\x00" in n.text for n in self.notes):
            raise ValueError("文档须为非空纯文本")
        if sum(len(n.text) for n in self.notes) > 40000:
            raise ValueError("资料总长度不超过 40000 字符")
        if (
            self.source == "arxiv"
            and not self.model
            and not any(c.isascii() and c.isalpha() for c in self.topic)
        ):
            raise ValueError("离线策略检索 arXiv 时请直接输入英文关键词")
        return self


class Plan(Strict):
    questions: list[Short] = Field(min_length=1, max_length=3)


class Search(Strict):
    query: Question


class Read(Strict):
    id: DocID


class Claim(Strict):
    text: Annotated[str, StringConstraints(min_length=1, max_length=380)]
    refs: list[DocID] = Field(min_length=1, max_length=5)


class Finish(Strict):
    claims: list[Claim] = Field(min_length=1, max_length=5)


class Abstain(Strict):
    reason: Literal["missing", "conflict"]


class Rejected(ValueError):
    """Feedback safe to put in the next observation."""


class Unavailable(Exception):
    """Permanent failure. Only safe messages reach persisted traces."""


class Transient(Exception):
    def __init__(self, message="服务暂时不可用", delay=0):
        self.delay = delay
        super().__init__(message)


TOOLS = {
    "plan": (Plan, "拆分为一到三个可检索的子问题。"),
    "search": (Search, "检索任务指定的数据源。只传关键词，不传网址。"),
    "recall": (Search, "检索用户主动收藏的历史证据。"),
    "read": (Read, "按候选编号读取一份资料，获得可引用的原文片段。"),
    "finish": (
        Finish,
        "用中文提交结论。每条必须列出已读的资料编号。不要在正文添加链接或引用编号。",
    ),
    "abstain": (
        Abstain,
        "读过的证据不能回答问题时结束。缺少所问信息选 missing，不同来源无法消解的冲突选 conflict。",
    ),
}


def schema(name):
    model, description = TOOLS[name]
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "strict": True,
            "parameters": model.model_json_schema(),
        },
    }


def parse(name, args, allowed):
    if not isinstance(name, str) or name not in allowed or name not in TOOLS:
        raise Rejected("不允许此工具，请从当前工具列表选择。")
    try:
        return TOOLS[name][0].model_validate(args).model_dump()
    except ValidationError as exc:
        fields = [".".join(map(str, error["loc"])) for error in exc.errors(include_input=False)]
        keys = [k for k in fields if k.split(".")[0] in TOOLS[name][0].model_fields]
        raise Rejected(
            "工具参数不符合约束，请核对格式、长度和必填字段 " + ", ".join(keys[:3])[:80]
        ) from None


def initial(spec: Study, model_id: str, skill: dict, docs: list, memories: list) -> dict:
    return {
        **spec.model_dump(exclude={"notes"}),
        "model_id": model_id,
        "guide": skill,
        "phase": "decide",
        "step": 0,
        "plan": [],
        "queries": [],
        "candidates": [],
        "evidence": [],
        "claims": [],
        "report": "",
        "observations": [],
        "pending": None,
        "usage": {"calls": 0, "input": 0, "output": 0, "estimated": 0},
        "end_reason": "",
        "reviews": {},
        "invalid": 0,
        "library": docs,
        "memories": memories,
    }
