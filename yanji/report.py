"""Portable reports; structural integrity is deliberately separate from semantic support."""

import re
from datetime import UTC, datetime

from .contracts import MAX_TOKENS, fingerprint, token_total
from .relevance import weak_match
from .retrieval import valid_link
from .windows import matches_request

VERDICTS = {"supported": "支持", "partial": "部分支持", "unsupported": "不支持"}


def review_hint(s):
    """Suggest review of a single short Chinese note. No effect on agent decisions."""
    if (
        s["end_reason"] != "模型归纳"
        or s["source"] != "notes"
        or len(s["evidence"]) != 1
        or not re.search("[一-鿿]{2}", s["topic"])
    ):
        return None
    e = s["evidence"][0]
    if e["origin"] != "notes" or e["offset"] or len(e["text"]) > 340:
        return None
    if not any(d["id"] == e["id"] and d["text"] == e["text"] for d in s["candidates"]):
        return None
    cue = weak_match(s["topic"], e["text"])
    return {"method": "sentence-overlap/1", "ref": e["id"], **cue} if cue else None


def verify(s):
    docs = {d["id"]: d for d in s["candidates"]}
    checked = {}
    for e in s["evidence"]:
        doc = docs.get(e["id"])
        if not doc:
            checked[e["id"]] = False
            continue
        identity = {k: doc[k] for k in ("title", "text", "url", "offset")}
        checked[e["id"]] = (
            fingerprint(identity) == doc["digest"] == e["digest"]
            and all(doc[k] == e[k] for k in ("title", "url", "offset"))
            and doc["origin"] == e["origin"]
            and doc.get("bookmark") == e.get("bookmark")
            and (
                "bookmark" not in doc
                or (
                    doc["origin"] == "memory"
                    and doc["bookmark"]["ref"]
                    == fingerprint([doc["url"], doc["offset"], doc["text"]])
                )
            )
            and 0 <= e["start"] < e["end"] <= len(doc["text"])
            and doc["text"][e["start"] : e["end"]] == e["text"]
        )
    claims = s["claims"]
    cited = sum(bool(c["refs"]) and all(checked.get(d, False) for d in c["refs"]) for c in claims)
    return {
        "claims": len(claims),
        "linked": cited,
        "spans": checked,
        "intact": bool(claims) and all(checked.values()) and cited == len(claims),
    }


def source_coverage(s):
    """Group read and cited passages by the same source key used at admission."""
    if s.get("skill") != "compare":
        return None
    cited = {ref for claim in s["claims"] for ref in claim["refs"]}
    groups = {}
    for doc in s["evidence"]:
        group = groups.setdefault(doc["url"], {"refs": [], "cited": []})
        group["refs"].append(doc["id"])
        if doc["id"] in cited:
            group["cited"].append(doc["id"])
    return {
        "required": s["guide"]["min_sources"],
        "read": len(groups),
        "cited": sum(bool(group["cited"]) for group in groups.values()),
        "groups": list(groups.values()),
    }


def bundle(s, events):
    selected = {e["id"] for e in s["evidence"]}
    packet = {
        "format": "yanji.research/2",
        "id": s["id"],
        "version": s["version"],
        "topic": s["topic"],
        "model": s["model_id"],
        "source": s["source"],
        "plan": s["plan"],
        "skill": s["skill"],
        "guide": s["guide"],
        "hybrid": s["hybrid"],
        "usage": s["usage"],
        "queries": s["queries"],
        "claims": s["claims"],
        "evidence": s["evidence"],
        "report": s["report"],
        "end_reason": s["end_reason"],
        "status": s["status"],
        "created": s["created"],
        "candidates": [d for d in s["candidates"] if d["id"] in selected],
        "verification": verify(s),
        "review_hint": review_hint(s),
        "reviews": s.get("reviews", {}),
        "events": events,
    }
    if coverage := source_coverage(s):
        packet["source_coverage"] = coverage
    if "token_budget" in s:
        packet["token_budget"] = s["token_budget"]
    return {**packet, "checksum": fingerprint(packet)}


def plain(value):
    return re.sub(r"([\\\x60*_{}\[\]()#+.!|<>~\-])", r"\\\1", " ".join(value.split()))


def _executed(events, tool):
    actions = [e for e in events if e["kind"] in ("tool", "approval", "decision")]
    if len(actions) < 2:
        return {}, {}
    decision, result = actions[-2:]
    if (
        decision["kind"] == "decision"
        and result["kind"] == "tool"
        and result["tool"] == decision["tool"] == tool
        and decision["step"] + 1 == result["step"]
        and decision.get("binding")
        and decision["binding"] == result.get("binding")
    ):
        return decision, result
    return {}, {}


def result_label(s, events):
    """A blocked submission doesn't establish that the underlying document lacks an answer."""
    if s["end_reason"] == "材料未覆盖问题":
        decision, _ = _executed(events, "abstain")
        if decision.get("guard", {}).get("proposed") == "finish":
            return "归纳提议未通过原文核对"
    return s["end_reason"]


def synthesis_spans(s, events):
    """Only the actual, executed finish can attest to the final request."""
    if s["status"] != "done" or s["end_reason"] != "模型归纳":
        return {}
    decision, result = _executed(events, "finish")
    ctx = decision.get("context", {})
    if (
        isinstance(decision.get("usage"), dict)
        and type(decision["usage"].get("calls")) is int
        and decision["usage"]["calls"] == 1
        and "replayed_seq" not in decision
        and result.get("evidence_digest") == ctx.get("evidence_digest")
        and matches_request(ctx, s["evidence"])
    ):
        return ctx["spans"]
    return {}


def markdown(s, events=None):
    events = s.get("events", []) if events is None else events
    spans = synthesis_spans(s, events)
    lines = [
        "# " + plain(s["topic"]),
        "",
        f"任务 {s['id']} · {plain(result_label(s, events))} · {datetime.fromtimestamp(s['created'], UTC):%Y-%m-%d %H:%M UTC}",
        "",
        "## 研究结果",
        "",
    ]
    if not s["claims"]:
        lines.extend([plain(s["report"]), ""])
    elif (
        s.get("model_id", s.get("model")) not in ("offline", None) and s["end_reason"] != "模型归纳"
    ):
        lines.extend(["本次未生成模型结论。以下为原文摘录。", ""])
    if hint := review_hint(s):
        lines.extend(
            [
                f"核对提示 · {hint['ref']} 的单句话最多匹配问题里的 {hint['matched']} / {hint['terms']} 个检索词项。"
                "请核对材料是否直接回答问题。同义改写也会触发提示。",
                "",
            ]
        )
    for i, claim in enumerate(s["claims"]):
        refs = " ".join(f"[{ref}](#{ref.lower()})" for ref in claim["refs"])
        review = s.get("reviews", {}).get(str(i))
        lines.extend([plain(claim["text"]) + " " + refs, ""])
        if review:
            lines.extend(["人工核对结果 · " + VERDICTS[review], ""])
    if coverage := source_coverage(s):
        lines.extend(
            [
                "## 出处核对",
                "",
                f"至少需要 {coverage['required']} 个出处，已读 {coverage['read']} 个，实际引用 {coverage['cited']} 个。",
                "同一文档的不同片段只计一次。不同出处之间仍可能存在转述。",
                "",
            ]
        )
        for group in coverage["groups"]:
            links = " ".join(f"[{ref}](#{ref.lower()})" for ref in group["refs"])
            used = "、".join(group["cited"]) or "未引用"
            lines.append(f"- {links} · 引用情况 {used}")
        lines.append("")
    lines.extend(["## 证据", ""])
    for e in s["evidence"]:
        lines.extend(["### " + e["id"], "", plain(e["title"]), ""])
        if "bookmark" in e:
            mark = e["bookmark"]
            lines.extend(
                [
                    f"收藏快照 · 源任务 {mark['from_job']} · {datetime.fromtimestamp(mark['saved'], UTC):%Y-%m-%d %H:%M UTC}",
                    "",
                ]
            )
        if e["url"].startswith("https://") and valid_link(e["url"]):
            lines.extend(["<" + e["url"] + ">", ""])
        base = e["offset"] + e["start"]
        pair = spans.get(e["id"])
        lines.extend([f"已读摘录 · 字符范围 [{base}, {base + len(e['text'])})", ""])
        if pair != [0, len(e["text"])]:
            lines.extend(["> " + plain(e["text"]), ""])
        if pair:
            lo, hi = pair
            raw = e["text"][lo:hi]
            # Preserve whitespace literally and keep untrusted Markdown inside the fence.
            fence = "`" * (1 + max([2, *(len(run) for run in re.findall(r"`+", raw))]))
            lines.extend([f"归纳请求原文 [{base + lo}, {base + hi})", "", fence, raw, fence, ""])
        elif s["end_reason"] == "模型归纳":
            lines.extend(["没有可核验的归纳请求范围，仅列出已读摘录。", ""])
        lines.extend([f"快照指纹 {e['digest']}", ""])
    if s.get("model_id", s.get("model")) not in ("offline", None):
        usage = s["usage"]
        budget = s.get("token_budget", MAX_TOKENS)
        used = token_total(usage)
        balance = f"剩余 {budget - used}" if used <= budget else f"超出 {used - budget}"
        lines.extend(
            [
                "## 模型用量",
                "",
                f"预算 {budget} tokens，已计 {used}，{balance}。"
                f"其中输入 {usage['input']}，输出 {usage['output']}，估算 {usage['estimated']}。"
                "估算用于限制后续请求，不代表实际账单。",
                "",
            ]
        )
        for event in events:
            if required := event.get("required_tokens"):
                lines.extend(
                    [f"事件 {event['seq']} 需预留 {required} tokens，余额不足，未发送。", ""]
                )
    lines.extend(
        [
            "## 范围与限制",
            "",
            "内置资料是人工整理的技术笔记。论文检索只读取摘要，百科检索只读取导言。字符范围基于保存的文本快照。",
            "自动检查引用编号、指纹和原文位置。结论是否得到充分支持仍需逐条复核。",
            "",
        ]
    )
    return "\n".join(lines)
