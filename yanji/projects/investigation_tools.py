"""Bounded, read-only tools for investigating one indexed source snapshot."""

import re
from collections import defaultdict

from .branches import analyze_branches
from .engine import _code_rows, _substantive
from .indexing import Sources
from .retrieval import ranked
from .tracing import build_trace

MAX_TEXT = 3800
MAX_ANCHORS = 36
MAX_REFS = 48
MAX_LINE = 240
OMITTED = "\n…结果已节选，不可据此排除其他情况。"


class _Result:
    """Keep a reference and its evidence only when its output fits."""

    def __init__(self, box):
        self.box = box
        self.text = ""
        self.refs = {}
        self.anchors = {}
        self.partial = False

    def add(self, text, refs=(), sites=()):
        keys = dict.fromkeys([*self.refs, *refs, *(r for r, _ in sites)])
        if len(keys) > MAX_REFS or len(self.text) + len(text) + 1 > MAX_TEXT - len(OMITTED):
            self.partial = True
            return False
        self.text += ("\n" if self.text else "") + text
        self.refs = keys
        for ref, n in sites:
            if len(self.anchors) >= MAX_ANCHORS:
                break
            if self.box._citable(ref, n):
                self.anchors[ref, n] = dict(ref=ref, line=n, quote=self.box._raw(ref, n))
        return True

    def finish(self, summary):
        return dict(
            summary=summary,
            refs=list(self.refs),
            text=(self.text or summary) + (OMITTED if self.partial else ""),
            anchors=list(self.anchors.values()),
        )


class Toolbox:
    """Only operate on the snapshot's indexed code, never on application records."""

    def __init__(self, data):
        self.data = {"files": data["files"], "chunks": data["chunks"]}
        self.src = Sources(self.data)
        self._masked = {}
        self._log_lines = set()
        self._condition_lines = set()
        self._traces = {}

    def run(self, tool: str, arg: str) -> dict:
        if not isinstance(tool, str) or not isinstance(arg, str) or not 1 <= len(arg) <= 1500:
            raise ValueError("工具名称或参数无效。")
        arg = arg.strip()
        if not arg or "\x00" in arg:
            raise ValueError("工具参数不能为空或包含空字符。")
        if tool == "search_code":
            return self._search(arg)
        if tool == "find_references":
            if not re.fullmatch(r"[A-Za-z_$][\w$]{0,127}", arg, re.ASCII):
                raise ValueError("请提供一个精确标识符。")
            return self._references(arg)
        actions = {
            "read_function": self._read,
            "trace_calls": self._trace,
            "analyze_branches": self._branches,
        }
        if tool not in actions:
            raise ValueError("未知调查工具。")
        if not re.fullmatch(r"S[1-9][0-9]{0,4}", arg) or arg not in self.src.parts:
            raise ValueError("请提供本快照中的单个源码编号。")
        return actions[tool](arg)

    def _numbers(self, ref):
        part = self.src.parts[ref]
        return range(part["start"], part["end"] + 1)

    def _raw(self, ref, n):
        idx = self.src.parts[ref]["file"]
        return self.data["files"][idx]["lines"][n - 1]

    def _code(self, ref, n):
        idx = self.src.parts[ref]["file"]
        if idx not in self._masked:
            rows = [row.strip() for row in _code_rows(self.data["files"][idx])]
            self._masked[idx] = rows
            # A logger's arguments may look like standalone calls on later lines.
            depth = 0
            for number, row in enumerate(rows, 1):
                if depth <= 0:
                    if re.match(r"^(?:log|logger|console)\.\w+\s*\(", row):
                        group = self._log_lines
                    elif re.match(r"^(?:}\s*else\s+)?if\s*\(", row):
                        group = self._condition_lines
                    else:
                        continue
                    depth = 0
                if re.search(r"\w", row):
                    group.add((idx, number))
                depth += row.count("(") - row.count(")")
        return self._masked[idx][n - 1]

    def _citable(self, ref, n):
        if n not in self._numbers(ref) or len(self._raw(ref, n)) > MAX_LINE:
            return False
        row = self._code(ref, n)
        part = self.src.parts[ref]
        if (part["file"], n) in self._log_lines:
            return False
        if (
            part["fn"]
            and re.match(rf"^(?:[\w$<>,.?[\]]+\s+)*{re.escape(part['name'])}\s*\(", row)
            and ";" not in row
        ):
            return False
        return (
            _substantive(row)
            or (part["file"], n) in self._condition_lines
            or bool(re.fullmatch(r"return\s+(?:true|false);", row.strip()))
        )

    def guard_target(self, ref, anchors):
        """Follow at most one direct Java predicate, never an inferred binding."""
        part = self.src.parts[ref]
        if self.data["files"][part["file"]]["lang"] != "Java" or not part["fn"]:
            return None
        conditions = {a["line"] for a in anchors if re.match(r"\s*if\s*\(", a["quote"])}
        if not conditions:
            return None
        for edge in self._links(ref)["edges"]:
            if (
                edge["source"] != ref
                or edge["line"] not in conditions
                or edge["kind"] != "call"
                or edge["confidence"] == "inferred"
            ):
                continue
            key = edge["target"]
            if key != ref and re.search(
                r"\b(?:boolean|Boolean)\s+\w+\s*\(", self.src.body(key).split("{", 1)[0]
            ):
                return key
        return None

    def _read(self, ref):
        out = _Result(self)
        out.add(self.src.label(ref), [ref])
        for n in self._numbers(ref):
            if not self._code(ref, n):
                continue
            if len(self._raw(ref, n)) > MAX_LINE:
                out.partial = True
                continue
            if not out.add(f"L{n} {self._raw(ref, n).strip()}", sites=[(ref, n)]):
                break
        return out.finish(f"已读取 {ref}，可引用 {len(out.anchors)} 行。")

    def _searchable(self, ref, n):
        row = self._code(ref, n).lower()
        # Lua Redis dispatch names are operations even though written as strings.
        # Only lift a literal first argument of an actual, unmasked call.
        if self.data["files"][self.src.parts[ref]["file"]]["lang"] == "Lua" and re.search(
            r"\bredis\.p?call\s*\(", row
        ):
            command = re.match(
                r"""^[^'";]*?\bredis\.p?call\s*\(\s*(['"])([\w.-]+)\1""", self._raw(ref, n)
            )
            if command:
                row += " " + command[2].lower()
        return row

    def _search(self, query):
        out = _Result(self)
        for hit in ranked(self.src, query, limit=8):
            ref = hit["ref"]
            tokens = set(hit["matched"] + hit["expanded"])
            title = self.src.label(ref)
            scores = []
            for n in self._numbers(ref):
                if self._citable(ref, n):
                    line = self._searchable(ref, n)
                    scores.append((sum(t in line for t in tokens), -n))
            score, neg = max(scores, default=(0, 0))
            if score:
                n = -neg
                out.add(f"{title}\nL{n} {self._raw(ref, n).strip()}", sites=[(ref, n)])
            elif any(t in title.lower() for t in tokens):
                out.add(title + "（名称命中）", [ref])
        return out.finish(f"检索到 {len(out.refs)} 个候选片段。")

    def _references(self, name):
        out = _Result(self)
        exact = re.compile(rf"(?<![\w$]){re.escape(name)}(?![\w$])")
        hits = set()
        for ref, part in self.src.parts.items():
            for n in self._numbers(ref):
                key = (part["file"], n)
                if key in hits or not exact.search(self._code(ref, n)):
                    continue
                if len(self._raw(ref, n)) > MAX_LINE:
                    out.partial = True
                    continue
                if not out.add(
                    f"{self.src.label(ref)}\nL{n} {self._raw(ref, n).strip()}",
                    sites=[(ref, n)],
                ):
                    return out.finish(f"已列出 {len(hits)} 行同名声明或使用。")
                hits.add(key)
        return out.finish(f"已列出 {len(hits)} 行同名声明或使用。")

    def _links(self, ref):
        if ref not in self._traces:
            self._traces[ref] = build_trace(self.data, ref, depth=8)
        return self._traces[ref]

    def _trace(self, ref):
        trace = self._links(ref)
        out = _Result(self)
        out.add(self.src.label(ref) + "\n" + "\n".join(trace["notes"]), [ref])

        def label(key):
            return f"{key} {self.src.parts[key]['name']}"

        for direction, edges in (("上游", trace["callers"]), ("下游", trace["edges"])):
            if direction == "上游" and len(edges) > 8:
                out.partial = True
                edges = edges[:8]
            for edge in edges:
                src, dst = edge["source"], edge["target"]
                sites = [(src, edge["line"])] + [(s["ref"], s["line"]) for s in edge["evidence"]]
                kind = "推断" if edge["confidence"] == "inferred" else "直接"
                extra = "".join(f" {r}:L{n}" for r, n in sites[1:])
                if not out.add(
                    f"{direction} {label(src)} L{edge['line']} → {label(dst)} "
                    f"({kind}·{edge['label']}){extra}",
                    [src, dst],
                    sites,
                ):
                    break
        return out.finish(f"已追踪 {ref} 的上下游，涉及 {len(out.refs)} 个片段。")

    def _branches(self, ref):
        result = analyze_branches(self.data, ref, self._links(ref)["edges"])
        paths = result["paths"]
        out = _Result(self)
        out.add(self.src.label(ref), [ref])
        if not paths:
            out.add(result["reason"])
            return out.finish(result["reason"])

        out.add(
            f"共 {len(paths)} 条静态候选路径。假设调用正常返回，不证明条件可达或投递成功。"
            "条件内部可能短路，未列为必经调用。"
        )
        conditions = {}
        calls = defaultdict(set)
        unbound = set()
        for path in paths:
            for check in path["checks"]:
                key = check["line"], check.get("end", check["line"]), check["text"]
                if key not in conditions:
                    conditions[key] = f"C{len(conditions) + 1}"
            for step in path["steps"]:
                for call in step["calls"]:
                    if not call.get("target"):
                        unbound.add(call["name"])
                    if self._citable(ref, call["line"]):
                        calls[call["name"]].add(call["line"])
        if unbound:
            out.add("部分调用无法唯一绑定。仅凭同名不能判定为同一目标。")
        repeated = {k: sorted(v) for k, v in calls.items() if len(v) > 1 and k not in unbound}
        for name, lines in repeated.items():
            out.add(
                f"反例候选 · 同名调用 {name} 位于 " + "、".join(f"L{n}" for n in lines),
                sites=[(ref, n) for n in lines],
            )
        for (n, end, expression), key in conditions.items():
            if not out.add(
                f"{key} L{n} {expression}", sites=[(ref, row) for row in range(n, end + 1)]
            ):
                return out.finish(f"{ref} 条件过多，已省略路径。")

        shown = 0
        for i, path in enumerate(paths, 1):
            checks = [
                conditions[c["line"], c.get("end", c["line"]), c["text"]]
                + ("=真" if c["value"] else "=假")
                for c in path["checks"]
            ]
            steps, sites, targets = [], [], []
            for step in path["steps"]:
                n = step["line"]
                sites.extend((ref, line) for line in range(n, step["end"] + 1))
                # Keep assignment context (e.g. which call supplied the next condition).
                text = step["text"]
                if step["calls"] and (len(text) > 84 or any(c["line"] != n for c in step["calls"])):
                    text = "、".join(f"{c['name']}@L{c['line']}" for c in step["calls"])
                    if step["kind"] != "statement":
                        text = step["kind"] + " " + text
                links = [c["target"] for c in step["calls"] if c.get("target")]
                targets.extend(links)
                if links:
                    text += " [" + ", ".join(links) + "]"
                steps.append(f"L{n} {text}")
            if not steps or path["steps"][-1]["kind"] == "statement":
                steps.append("到方法末尾")
            if not out.add(
                f"路径{i} {' '.join(checks)} ⇒ " + " → ".join(steps),
                targets,
                sites,
            ):
                break
            shown += 1
        answer = out.finish(f"{ref} 已展示 {shown}/{len(paths)} 条静态路径。")
        if not out.partial and shown == len(paths) and len(paths) <= 10:
            details = self._path_details(paths)
            if details:
                answer["paths"] = details
        return answer

    @staticmethod
    def _path_details(paths):
        """Project the same AST paths, all or none, in source statement order."""
        details = []
        remaining = 5200
        for path in paths:
            checks, steps = path["checks"], path["steps"]
            calls = [
                {"line": call["line"], "name": call["name"]}
                for step in steps
                for call in step["calls"]
            ]
            remaining -= sum(len(c["text"]) for c in checks) + sum(len(c["name"]) for c in calls)
            if len(checks) > 10 or len(calls) > 20 or remaining < 0:
                return []
            last = steps[-1] if steps else None
            exit_line = last["line"] if last and last["kind"] in ("return", "throw") else None
            detail = dict(checks=checks, calls=calls, exit=exit_line)
            unbound = {c["name"] for s in steps for c in s["calls"] if not c.get("target")}
            if unbound:
                detail["unbound"] = sorted(unbound)
            details.append(detail)
        return details
