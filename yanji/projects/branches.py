"""Bounded Java if/else path exploration. No code execution or evaluation of inputs."""

import re
from collections import defaultdict

from .indexing import parser_for
from .tracing import Graph

MAX_PATHS = 32
MAX_STEPS = 90
MAX_CHECKS = 14


class UnsupportedPath(Exception):
    pass


def _text(node):
    return " ".join(node.text.decode("utf-8", "replace").split())


def _methods(root, start):
    stack = [root]
    while stack:
        current = stack.pop()
        if current.type in ("method_declaration", "constructor_declaration"):
            if current.start_point.row == start:
                yield current
        elif current.start_point.row <= start <= current.end_point.row:
            stack.extend(current.named_children)


def _line(node):
    return node.start_point.row + 1


def _statement(node):
    # A call in a lambda or a short-circuit expression would not necessarily run.
    # Fail closed instead of turning a possible call into a quiz answer.
    todo = [node]
    calls = []
    while todo:
        item = todo.pop()
        if item.type in (
            "lambda_expression",
            "class_body",
            "ternary_expression",
            "switch_expression",
            "&&",
            "||",
        ):
            raise UnsupportedPath
        if item.type == "method_invocation":
            name = item.child_by_field_name("name")
            if name:
                calls.append(
                    {
                        "name": _text(name),
                        "line": _line(name),
                        "byte_column": name.start_point.column,
                    }
                )
        todo.extend(reversed(item.children))
    kind = {"return_statement": "return", "throw_statement": "throw"}.get(node.type, "statement")
    text = _text(node)
    if len(text) > 550 or len(calls) > 20:
        raise UnsupportedPath
    return {
        "line": _line(node),
        "end": node.end_point.row + 1,
        "text": text,
        "calls": calls,
        "kind": kind,
    }


def _paths(block):
    # Work items are (remaining AST nodes, condition outcomes, statements).
    pending = [(block.named_children, [], [])]
    paths = []
    while pending:
        nodes, checks, steps = pending.pop()
        if len(nodes) > MAX_STEPS or len(steps) > MAX_STEPS or len(checks) > MAX_CHECKS:
            raise UnsupportedPath
        if not nodes:
            paths.append({"checks": checks, "steps": steps})
            continue
        node, rest = nodes[0], nodes[1:]
        if node.type in ("line_comment", "block_comment", ";"):
            pending.append((rest, checks, steps))
        elif node.type == "block":
            pending.append((node.named_children + rest, checks, steps))
        elif node.type == "if_statement":
            condition = node.child_by_field_name("condition")
            if not condition or condition.has_error:
                raise UnsupportedPath
            expression = _text(condition)
            if len(expression) > 450 or len(paths) + len(pending) + 2 > MAX_PATHS:
                raise UnsupportedPath
            if expression.startswith("(") and expression.endswith(")"):
                expression = expression[1:-1]
            for value, field in ((False, "alternative"), (True, "consequence")):
                branch = node.child_by_field_name(field)
                check = {"line": _line(condition), "text": expression, "value": value}
                if condition.end_point.row + 1 > check["line"]:
                    check["end"] = condition.end_point.row + 1
                pending.append((([branch] if branch else []) + rest, checks + [check], steps))
        elif node.type in (
            "local_variable_declaration",
            "expression_statement",
            "return_statement",
            "throw_statement",
        ):
            info = _statement(node)
            pending.append((rest if info["kind"] == "statement" else [], checks, steps + [info]))
        else:
            raise UnsupportedPath
    return paths


def analyze_branches(data, ref, edges):
    part = next((c for c in data["chunks"] if c["id"] == ref), None)
    if not part:
        raise KeyError(ref)
    f = data["files"][part["file"]]
    if f["lang"] != "Java" or not part["fn"]:
        return {"paths": [], "reason": "分支推演目前支持 Java 方法中的 if、else 和提前返回。"}
    parser = parser_for("Java")
    if parser is None:
        return {"paths": [], "reason": "没有可用的 Java 语法解析器。"}
    tree = parser.parse("\n".join(f["lines"]).encode())
    matches = list(_methods(tree.root_node, part["start"] - 1))
    if len(matches) != 1 or matches[0].has_error or matches[0].end_point.row + 1 > part["end"]:
        return {"paths": [], "reason": "当前片段未包含完整、可独立定位的方法体。"}
    body = matches[0].child_by_field_name("body")
    try:
        if not body:
            raise UnsupportedPath
        paths = _paths(body)
    except UnsupportedPath:
        return {
            "paths": [],
            "reason": "此方法含复杂控制流或路径过多。为避免误判，仅展示静态调用关系。",
        }
    if len(paths) < 2:
        return {"paths": [], "reason": "该方法内没有可切换的 if 分支。"}
    # Only ask about named project calls, and only when the targets differ
    # between paths. No assumption about what external dependencies do.
    names = {c["id"]: c["name"] for c in data["chunks"]}
    # Both passes parse the same UTF-8 snapshot. A line and spelling alone
    # cannot distinguish e.g. if (ok) a.ack(); else b.ack().
    sites = defaultdict(set)
    for edge in edges:
        if edge["source"] == ref and edge["kind"] == "call" and "byte_column" in edge:
            key = edge["line"], edge["byte_column"], names[edge["target"]]
            sites[key].add(edge["target"])

    # Avoid yes/no exercises about calls inside conditions or ambiguous
    # receivers. Short circuit evaluation could change their reachability.
    conditional = {
        name
        for path in paths
        for check in path["checks"]
        for name in re.findall(r"([A-Za-z_$]\w*)\s*\(", check["text"], re.ASCII)
    }
    resolved = defaultdict(set)
    calls = [c for path in paths for step in path["steps"] for c in step["calls"]]
    for call in calls:
        matches = sites.get((call["line"], call["byte_column"], call["name"]))
        # Missing edges (including truncated traces) must prevent negative
        # quiz answers about this method even if another occurrence resolves.
        resolved[call["name"]].update(matches or {None})
    for call in calls:
        targets = resolved[call["name"]]
        if call["name"] not in conditional and len(targets) == 1 and None not in targets:
            call["target"] = next(iter(targets))
    return {"paths": paths, "reason": ""}


QUALIFIER = re.compile(
    r"只有|才会|才执行|才确认|始终|必须|一律|仅当|总是|唯一途径|\bonly\b|\balways\b", re.I
)
OPERATIONS = (
    (r"确认消息|确认|回执|\bxack\b", {"ack", "acknowledge", "xack"}),
    (r"回滚|回补", {"rollback", "restore", "refund"}),
    (r"提交事务|事务提交", {"commit"}),
    (r"重试", {"retry", "resend"}),
)


def attach_checks(data, entries):
    """Attach read-time witnesses to claims containing restrictive language.

    The original record is never updated. Multiple sites are an invitation
    to inspect alternatives, not an automatic refutation of the claim.
    """
    wanted = [e for e in entries if e["kind"] == "audit" and QUALIFIER.search(e["claim"])]
    if not wanted:
        return
    graph = Graph(data)
    graph.parse()
    cache = {}
    for entry in wanted:
        chosen = entry.get("review", entry)
        claim = entry["claim"]
        verbs = set(re.findall(r"[A-Za-z_$]\w*", claim.lower(), re.ASCII))
        for pattern, names in OPERATIONS:
            if re.search(pattern, claim, re.I):
                verbs.update(names)
        relevant = list(dict.fromkeys(chosen.get("refs", []) + entry.get("read", [])))
        for ref in relevant:
            sites = defaultdict(set)
            for edge in graph.edges.get(ref, ()):
                if edge["kind"] == "call" and graph.parts[edge["target"]]["name"].lower() in verbs:
                    sites[edge["target"]].add(edge["line"])
            if not any(len(rows) > 1 for rows in sites.values()):
                continue
            if ref not in cache:
                cache[ref] = analyze_branches(data, ref, graph.edges[ref])["paths"]
            paths = cache[ref]
            for target, lines in sites.items():
                if len(lines) < 2:
                    continue
                instances = []
                for index, path in enumerate(paths):
                    matched = [
                        call["line"]
                        for step in path["steps"]
                        for call in step["calls"]
                        if call.get("target") == target
                    ]
                    if matched:
                        instances.append(
                            dict(
                                index=index,
                                lines=matched,
                                guard=path["checks"][-1] if path["checks"] else None,
                            )
                        )
                if {line for hit in instances for line in hit["lines"]} != lines:
                    continue
                chosen["witness"] = dict(
                    ref=ref,
                    target=target,
                    total=len(paths),
                    sites=sorted(lines),
                    instances=instances,
                )
                break
            if "witness" in chosen:
                break
