"""Read-only checks on recorded evidence. A location match is not a truth judgment."""

import re
from collections import Counter

from .engine import _code_rows

_XADD_URL = "https://redis.io/docs/latest/commands/xadd/"
_LOCATION = re.compile(
    r"(?<![a-z0-9_])(?:([SL])([0-9]{1,8})\s*[:：]\s*L?([0-9]{1,9})"
    r"|L([0-9]{1,9})|第\s*([0-9]{1,9})\s*行)(?![a-z0-9_])",
    re.I,
)
_CALL = re.compile(r"""\bredis\.p?call\s*\(\s*(['"])([a-z][a-z0-9_.-]*)\1""", re.I)
_AUTO_ID = re.compile(r"""\s*,\s*(?:[^\s,'"()]+|'[^']*'|"[^"]*")\s*,\s*(['"])\*\1\s*(?:,|$)""")
_STAMP = re.compile(
    r"(?:\*|星号)[’'”\"`\s]*(?:表示|代表|就是|等于|意为|是|means|is)\s*"
    r"(?:当前|毫秒|当前毫秒|the |a |current )?(?:时间戳|timestamp)(?=[，。！？,.!?\s】）)]|$)",
    re.I,
)
_NAMED = re.compile(
    r"(?:调用|使用|执行|通过|命令为|命令是)\s*[`'\"]?"
    r"(xadd|xack|xreadgroup|incrby|incr|decrby|decr|sadd|sismember|set|get|hset|hget)"
    r"(?![a-z0-9_])",
    re.I,
)
_ORDER = re.compile(
    r"先(?:调用|执行)?\s*`?([a-z_$][a-z0-9_$]*)(?:\(\))?`?[\s,，、]+"
    r"(?:再|随后)(?:调用|执行)?\s*`?([a-z_$][a-z0-9_$]*)(?![a-z0-9_$])",
    re.I,
)
_DIRECT = re.compile(r"^\s*(?:[a-z_$][a-z0-9_$]*\.)*([a-z_$][a-z0-9_$]*)\s*\(", re.I)
_CONFLICT = {
    "snapshot_mismatch",
    "invalid_location",
    "quote_mismatch",
    "unseen_anchor",
    "redis_xadd_id",
    "unknown_reference",
}


def _identity(anchor):
    if isinstance(anchor, dict):
        ref, n, quote = anchor.get("ref"), anchor.get("line"), anchor.get("quote")
        if isinstance(ref, str) and type(n) is int and isinstance(quote, str):
            return ref, n, quote
    return None


class _Evidence:
    def __init__(self, data, run):
        self.files = data["files"]
        self.parts = {c["id"]: c for c in data["chunks"]}
        self.masked = {}
        self.matches = all(
            run.get(k) == data.get(d)
            for k, d in (("sha", "sha"), ("pid", "id"))
            if k in run and d in data
        )
        self.read = {
            _identity(a)
            for s in run.get("steps", [])
            if not s.get("skipped")
            for a in s.get("anchors", [])
        }
        self.unique = set()

    def locate(self, ref, n):
        part = self.parts.get(ref)
        if not part or not (part["start"] <= n <= part["end"]):
            return None
        i = part["file"]
        if 0 <= i < len(self.files) and 1 <= n <= len(self.files[i]["lines"]):
            return i
        return None

    def check(self, citations, issues):
        if not self.matches:
            issues["snapshot_mismatch"] = "记录与当前项目或提交不匹配，请打开调查时的快照。"
            return []
        valid = {}
        for a in citations:
            key = _identity(a)
            if key is None or (i := self.locate(key[0], key[1])) is None:
                issues["invalid_location"] = "引用超出对应片段或行号格式无效。"
                continue
            ref, n, quote = key
            if self.files[i]["lines"][n - 1] != quote:
                issues["quote_mismatch"] = f"{ref}:{n} 的引文与快照原文不一致。"
            elif key not in self.read:
                issues["unseen_anchor"] = f"本次工具记录中找不到 {ref}:{n} 的同一条原文。"
            else:
                self.unique.add((i, n))
                valid[ref, n] = dict(ref=ref, line=n, quote=quote)
        return list(valid.values())

    def code(self, a):
        i = self.parts[a["ref"]]["file"]
        if i not in self.masked:
            self.masked[i] = _code_rows(self.files[i])
        return self.files[i]["lang"], self.masked[i][a["line"] - 1]


def _check_locations(source, text, anchors, issues):
    places = {(a["ref"], a["line"]) for a in anchors}
    for m in _LOCATION.finditer(text):
        tag, fragment, line, bare, chinese = m.groups()
        number = int(line or bare or chinese)
        if tag:
            ref = "S" + fragment
            if tag.upper() == "L" and (ref, number) in places:
                issues["mixed_line_ref"] = (
                    f"正文混用了片段和行号。{m[0]} 应按 {ref}:{number} 查看。"
                )
                continue
            if tag.upper() == "S" and source.locate(ref, number) is None:
                issues["unknown_reference"] = f"正文的 {m[0]} 超出了快照中该片段的范围。"
                continue
            matched = tag.upper() == "S" and (ref, number) in places
        else:
            matched = any(n == number for _, n in places)
        if not matched:
            issues["uncited_line"] = f"正文标注的 {m[0]} 没有对应的有效引用，请核对行号。"


def _check_calls(source, text, anchors, issues):
    """Only reason about explicit calls. Never infer runtime order from line numbers."""
    commands = set()
    auto_id = False
    direct = {}
    for a in anchors:
        lang, code = source.code(a)
        if m := _DIRECT.match(code):
            direct.setdefault(m[1], []).append((a["ref"], a["line"]))
        if lang != "Lua" or not re.search(r"\bredis\.p?call\s*\(", code):
            continue
        # Ignore command-looking literals and comments. Limit to the first simple dispatch.
        row = a["quote"]
        m = _CALL.search(row)
        if m and not re.search(r"""['";]|--""", row[: m.start()]):
            commands.add(m[2].lower())
            if m[2].lower() == "xadd" and _AUTO_ID.match(row, m.end()):
                auto_id = True

    for m in _ORDER.finditer(text):
        first, second = direct.get(m[1], []), direct.get(m[2], [])
        if (
            len(first) == len(second) == 1
            and first[0][0] == second[0][0]
            and first[0][1] > second[0][1]
        ):
            issues["statement_order"] = (
                f"当前片段中 {m[2]} 在第 {second[0][1]} 行，{m[1]} 在第 {first[0][1]} 行。"
                "与正文描述的顺序相反，请核对分支和调用路径。"
            )
    if not commands:
        return
    for clause in re.split(r"[。！？\n]", text):
        if re.search(r"并非|不是|没有|不表示|不要|错误|误解|未调用|未执行|不使用|不代表", clause):
            continue
        if (
            auto_id
            and _STAMP.search(clause)
            and not re.search(r"序列号|自动生成|sequence", clause, re.I)
        ):
            issues["redis_xadd_id"] = (
                "XADD 的 * 要求 Redis 自动生成条目 ID。ID 由毫秒部分和序列号组成，"
                "不能将 * 直接解释为时间戳。"
            )
        named = {m[2].lower() for m in _CALL.finditer(clause)}
        named.update(m[1].lower() for m in _NAMED.finditer(clause))
        if missing := named - commands:
            names = "、".join(sorted(missing)).upper()
            issues["redis_command_mismatch"] = f"所引 Lua 调用中未定位到 {names}，请核对实际命令。"


def _item(source, key, text, citations, summary=()):
    issues = {}
    anchors = source.check(citations, issues)
    # A summary can be checked against its findings, but cannot inherit their citations.
    context = anchors if key != "answer" else summary
    _check_locations(source, text, context, issues)
    _check_calls(source, text, context, issues)
    status = "located" if anchors else "unverified"
    if issues:
        status = "conflict" if _CONFLICT.intersection(issues) else "review"
    reasons = [dict(code=k, message=v) for k, v in issues.items()]
    for reason in reasons:
        if reason["code"] == "redis_xadd_id":
            reason["url"] = _XADD_URL
    return dict(key=key, status=status, issues=reasons, anchors=anchors)


def verify(data, run):
    """Recompute from a pinned snapshot and the saved read ledger. Never edit the report."""
    source = _Evidence(data, run)
    report = run.get("report")
    items = []
    if report:
        for i, f in enumerate(report.get("findings", [])):
            items.append(_item(source, f"f{i}", f["text"], f.get("anchors") or []))
        context = [a for item in items for a in item["anchors"]]
        items.insert(0, _item(source, "answer", report["answer"], [], context))
    counts = Counter(item["status"] for item in items)
    return dict(
        items=items,
        stats=dict(
            total=len(items),
            conflicts=counts["conflict"],
            review=counts["review"],
            located=counts["located"],
            unique_lines=len(source.unique),
        ),
    )


def reference_notes(evidence):
    """Only add a protocol reminder for a literal auto-ID dispatch in the supplied evidence."""
    for anchor in evidence.values():
        row = anchor["quote"].strip()
        match = _CALL.match(row)
        if match and match[2].lower() == "xadd" and _AUTO_ID.match(row, match.end()):
            return "\n术语提示（Redis XADD 文档）：ID 参数 * 请求 Redis 自动生成条目 ID，包含毫秒和序列号。只在问题涉及 ID 时解释。"
    return ""
