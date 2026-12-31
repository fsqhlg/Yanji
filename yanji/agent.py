"""One decision, one checked tool, one durable observation. No hidden callbacks."""

import re
import unicodedata

from .contracts import (
    MAX_CANDIDATES,
    MAX_READS,
    MAX_SEARCHES,
    MAX_STEPS,
    MAX_TOKENS,
    Rejected,
    memory_id,
    parse,
    token_total,
)
from .retrieval import add_candidates, alternative, broaden, rank
from .semantic import fuse
from .windows import NUMBER, visible_evidence, window


def unread(s):
    seen = {e["id"] for e in s["evidence"]}
    options = [d for d in s["candidates"] if d["id"] not in seen]
    # Enforce the final source slot in both tool schema and validation. A single
    # source can still be read when no different document was retrieved.
    sources = {e["url"] for e in s["evidence"]}
    missing = s["guide"]["min_sources"] - len(sources)
    if missing > 0 and MAX_READS - len(seen) <= missing:
        return [d for d in options if d["url"] not in sources] or options
    return options


def scope_count(s):
    return len({d["url"] for d in s["evidence"]})


def minimum(s):
    """A multi-part question deserves another source when one is available."""
    goal = s["guide"]["min_sources"]
    multipart = re.search(r"同时|并且|并避免|以及|分别|各自|区别|对比", s["topic"])
    if multipart and s["model"] and len({d["url"] for d in s["candidates"]}) >= 2:
        goal = max(goal, 2)
    return goal


def available(s):
    if not s["plan"]:
        return ["plan"]
    tools = []
    if scope_count(s) >= minimum(s):
        tools.append("finish")
        if s["model"]:
            tools.append("abstain")
    if len(s["evidence"]) < MAX_READS:
        if unread(s):
            tools.append("read")
        if len(s["candidates"]) < MAX_CANDIDATES:
            if sum(q["tool"] == "search" for q in s["queries"]) < MAX_SEARCHES:
                tools.append("search")
            if s["memories"] and not any(q["tool"] == "recall" for q in s["queries"]):
                tools.append("recall")
    if s["model"] and "read" in tools and s["queries"]:
        # If the latest search returned fresh results, inspect one before paying to search again.
        fresh = set(s["queries"][-1]["ids"])
        if fresh and not fresh.intersection(d["id"] for d in s["evidence"]):
            return ["read"]
    if s["model"] and "finish" in tools and (s["invalid"] or s["step"] >= MAX_STEPS - 1):
        return ["finish", "abstain"]
    return tools


def limit(s):
    if s["step"] >= MAX_STEPS:
        return "步骤上限"
    if token_total(s["usage"]) >= s.get("token_budget", MAX_TOKENS):
        return "用量上限"
    if s["invalid"] >= 3:
        return "连续三次无效决策"
    if not available(s):
        return "已无可用资料"
    return ""


def excerpts(s):
    return [{"text": e["text"], "refs": [e["id"]]} for e in s["evidence"]]


INSUFFICIENT = "可核对的资料不足，无法形成结论。"


def evidence_report(s, reason):
    """Fail visibly: never attribute deterministic excerpts to a model."""
    if scope_count(s) < minimum(s):
        s["claims"] = []
        s["report"] = INSUFFICIENT
        s["end_reason"] = reason or "证据不足"
    else:
        s["claims"] = excerpts(s)
        s["report"] = render(s["claims"])
        s["end_reason"] = reason or "原文摘录"
    s["phase"] = "done"
    s["pending"] = None


def render(claims):
    return "\n\n".join(c["text"] + " " + " ".join(f"[{d}]" for d in c["refs"]) for c in claims)


def recovery_query(s):
    if (
        s["source"] not in ("notes", "library")
        or not s["invalid"]
        or available(s) != ["search"]
        or not s["queries"]
    ):
        return None
    return broaden(
        s["topic"],
        s["library"],
        {d["url"] for d in s["candidates"]},
        {q["query"].casefold() for q in s["queries"]},
    )


def local_decision(s):
    """Offline policy with query reformulation, curated memory and explicit abstention."""
    tools = available(s)
    topic = s["topic"]
    expanded = alternative(topic)
    if "plan" in tools:
        questions = [topic[:120]]
        if expanded and s["source"] == "library":
            questions.append(expanded[:120])
        return "plan", {"questions": questions}
    if "recall" in tools:
        return "recall", {"query": topic}
    queries = [q["query"] for q in s["queries"] if q["tool"] == "search"]
    if "search" in tools and not queries:
        return "search", {"query": topic}
    if "read" in tools and (len(s["evidence"]) < s["guide"]["target"] or "finish" not in tools):
        seen = {e["url"] for e in s["evidence"]}
        options = unread(s)
        next_doc = next((d for d in options if d["url"] not in seen), options[0])
        return "read", {"id": next_doc["id"]}
    if (
        "search" in tools
        and s["source"] == "library"
        and expanded
        and expanded.casefold() not in {q.casefold() for q in queries}
        and len(s["evidence"]) < s["guide"]["target"]
    ):
        return "search", {"query": expanded}
    if "finish" in tools:
        return "finish", {"claims": excerpts(s)}
    return None


_MARKER = re.compile(r"(?:^|(?<=[。！？；：:\n]))[ \t]*([1-9]\d?)[.、)][ \t]+(?=[^\d\s])")


def quantities(text):
    """Ignore only complete, consecutive lists. Standalone numbers still require a source."""
    text = unicodedata.normalize("NFKC", text)
    markers = [int(m.group(1)) for m in _MARKER.finditer(text)]
    if len(markers) > 1 and markers == list(range(1, len(markers) + 1)):
        text = _MARKER.sub(" ", text)
    return set(NUMBER.findall(text))


def abstention_report(reason, guard=None):
    if guard:
        return guard["detail"] + " 暂不自动给出结论，请核对下方原文。"
    if reason == "conflict":
        return "已读资料之间存在未解决的分歧，暂不下结论。请在证据中核对来源、时间和适用范围。"
    return "已读资料没有直接回答所问的信息。建议补充相关资料后再研究。"


def validate(s, name, args, *, visible=None):
    original = args
    args = parse(name, args, available(s))
    if name in ("search", "recall"):
        query = " ".join(args["query"].split())
        if not query or any(
            q["tool"] == name and q["query"].casefold() == query.casefold() for q in s["queries"]
        ):
            raise Rejected("检索词已使用，请改写或阅读候选。")
        if name == "search" and s["source"] == "arxiv" and not re.search("[A-Za-z]", query):
            raise Rejected("arXiv 请使用英文关键词。")
        args["query"] = query
    elif name == "read":
        if args["id"] not in {d["id"] for d in unread(s)}:
            raise Rejected("候选不存在或已经读过，请使用未读编号。")
    elif name == "abstain":
        if args["reason"] == "conflict" and scope_count(s) < 2:
            raise Rejected("核对来源冲突至少要读过两个不同出处。")
    elif name == "finish":
        if not s["model"]:
            # Claim parsing trims generated prose. A local excerpt must bind the exact
            # evidence, including whitespace. Re-decide any old, trimmed pending intent.
            verbatim = excerpts(s)
            if original["claims"] != verbatim:
                raise Rejected("本地摘录与已读原文不一致，请重新生成。")
            args["claims"] = verbatim
        shown = visible_evidence(s["evidence"], visible, s["candidates"])
        evidence = {e["id"]: e["text"] for e in shown}
        used = set()
        for claim in args["claims"]:
            refs = claim["refs"]
            if not set(refs) <= evidence.keys() or len(set(refs)) != len(refs):
                raise Rejected("每条结论只可引用已读编号，不能重复或编造引用。")
            if s["model"]:
                text = claim["text"]
                key = re.sub(r"[^\w]", "", text.casefold())
                goals = {re.sub(r"[^\w]", "", q.casefold()) for q in [s["topic"], *s["plan"]]}
                if not key or key in goals or text.endswith(("?", "？")):
                    raise Rejected("不能把问题当成结论。请根据已读证据，陈述具体做法或事实。")
                if re.search(r"\[(?:D?\d+)\]|https?://", claim["text"], re.I):
                    raise Rejected("请把引用放入 refs，正文不要写链接或引用标记。")
                facts = set().union(*(quantities(evidence[r]) for r in refs))
                if not quantities(claim["text"]) <= facts:
                    raise Rejected("数字在所引片段中找不到，请核对或删去。")
            used.update(refs)
        if len({e["url"] for e in s["evidence"] if e["id"] in used}) < minimum(s):
            raise Rejected("本技能要求引用更多不同的资料。")
    return {"name": name, "args": args}


def network_call(s, call):
    return call["name"] == "search" and s["source"] in {"arxiv", "wiki"}


def observe(s, tool, message, *, rejected=False):
    s["step"] += 1
    s["invalid"] = s["invalid"] + 1 if rejected else 0
    s["observations"].append({"step": s["step"], "tool": tool, "result": message})
    s["pending"] = None
    if s["phase"] != "done":
        s["phase"] = "decide"


def admit_candidates(s, docs, origin):
    """Keep ranked hits and stable IDs. Only replace a redundant new tail before publication."""
    found = add_candidates(s, docs, origin)
    if not found or s["guide"]["min_sources"] < 2:
        return found
    items = s["candidates"]
    sources = {d["url"] for d in items}
    if len(sources) >= s["guide"]["min_sources"]:
        return found
    # A long upload may occupy every new slot. Let the existing admission
    # rules validate the next distinct hit against ALL earlier documents.
    tail = items[-1]
    if not any(d["url"] == tail["url"] for d in items[:-1]):
        return found
    for doc in docs:
        if doc["url"] in sources or doc["text"] == tail["text"]:
            continue
        trial = {"candidates": items[:-1]}
        if add_candidates(trial, [doc], origin):
            items[-1] = trial["candidates"][-1]
            break
    return found


def apply(s, call, external=None):
    """Only local computation here. The runner supplies results after off-lock I/O."""
    name = call["name"]
    args = validate(s, name, call["args"])["args"]
    if name == "plan":
        s["plan"] = args["questions"]
        message = f"拆分为 {len(s['plan'])} 个研究问题"
    elif name in ("search", "recall"):
        query = args["query"]
        origin = "memory" if name == "recall" else s["source"]
        if network_call(s, call):
            if external is None:
                raise Rejected("缺少已授权的检索结果")
            docs = external
        else:
            pool = external if name == "recall" else s["library"]
            if pool is None:
                raise Rejected("召回前必须重新核对收藏权限")
            docs = rank(pool, query)
            if s["hybrid"]:
                docs = fuse(pool, query, docs)
        found = admit_candidates(s, docs, origin)
        if name == "recall":
            # Revisions at the same URL and offset may carry different permissions.
            bookmarks = {d["bookmark"]["ref"]: d["bookmark"] for d in docs}
            for d in s["candidates"]:
                if d["id"] in found:
                    d["bookmark"] = bookmarks[memory_id(d)]
            s["memories"] = []
        s["queries"].append({"tool": name, "query": query, "ids": found})
        message = f"检索「{query}」新增 {len(found)} 条候选"
    elif name == "read":
        doc = next(d for d in unread(s) if d["id"] == args["id"])
        s["evidence"].append(window(doc, s["topic"] + " " + " ".join(s["plan"])))
        message = f"已读取 {doc['id']} · {doc['title']}"
    elif name == "finish":
        s["claims"] = args["claims"]
        s["report"] = render(s["claims"])
        s["end_reason"] = "模型归纳" if s["model"] else "原文摘录"
        s["phase"] = "done"
        message = f"已生成 {len(s['claims'])} 条带引用的结果"
    elif name == "abstain":
        conflict = args["reason"] == "conflict"
        s["end_reason"] = "来源存在冲突" if conflict else "材料未覆盖问题"
        s["claims"] = []
        s["report"] = abstention_report(args["reason"], call.get("guard"))
        s["phase"] = "done"
        message = s["end_reason"]
    else:
        raise Rejected("未知工具")
    observe(s, name, message)
    return message
