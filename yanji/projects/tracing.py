"""Bounded source-level navigation from a saved commit, without executing it.

Use syntax trees to find *calls*, not every occurrence of a method name.
Never fall back to matching a unique spelling across unrelated files.
"""

import re
from collections import defaultdict, deque

from .indexing import DECL, parser_for

MAX_EDGES = 48
MAX_CALLS = 25000
MAX_VISITS = 500000
COMMENTS = {"line_comment", "block_comment", "comment"}
NESTED = DECL | {
    "class_body",
    "class_definition",
    "lambda",
    "lambda_expression",
    "arrow_function",
    "function_expression",
}


def field(node, name):
    return node.child_by_field_name(name) if node else None


def text(node):
    if not node or node.end_byte - node.start_byte > 512:
        return ""
    return node.text.decode("utf-8", errors="replace")


def line(node):
    return node.start_point.row + 1


def children(node):
    return [c for c in node.named_children if c.type not in COMMENTS] if node else []


def simple_type(node):
    if node and node.type == "generic_type":
        node = node.named_child(0)
    return text(node)


def receiver(node):
    obj = text(field(node, "object"))
    return obj.removeprefix("this.")


class Graph:
    def __init__(self, data):
        self.files = data["files"]
        self.parts = {c["id"]: c for c in data["chunks"]}
        self.by_file = defaultdict(list)
        self.scripts = defaultdict(list)
        for c in self.parts.values():
            idx = c["file"]
            self.by_file[idx].append(c)
            if c["start"] == 1 and self.files[idx]["lang"] == "Lua":
                path = self.files[idx]["path"]
                resource = path.split("/resources/")[-1].removeprefix("resources/")
                self.scripts[resource].append(c["id"])
        self.defs = defaultdict(list)
        self.implementations = defaultdict(set)
        self.pending = []
        self.topics = defaultdict(list)
        self.sends = []
        self.key_lists = defaultdict(list)
        self.streams = defaultdict(list)
        self.constants = defaultdict(list)
        self.edges = defaultdict(list)
        self.skipped = set()
        self.limited = False
        self.visits = 0

    def location(self, ref, number):
        f = self.files[self.parts[ref]["file"]]
        return dict(ref=ref, line=number, snippet=f["lines"][number - 1].strip()[:240])

    def site(self, method_ref, n):
        # Two compact methods can share a physical line. Prefer the enclosing
        # declaration over the line index, except in a continuation chunk.
        if n <= self.parts[method_ref]["end"]:
            return method_ref
        return self.lines.get(n)

    def link(
        self, src, dst, number, label, kind="call", inferred=False, evidence=(), *, byte_column=None
    ):
        if not dst or not src or src == dst:
            return
        at = self.location(src, number)
        self.edges[src].append(
            dict(
                source=src,
                target=dst,
                line=number,
                **({"byte_column": byte_column} if byte_column is not None else {}),
                snippet=at["snippet"],
                label=label,
                kind=kind,
                confidence="inferred" if inferred else "direct",
                evidence=[self.location(key, n) for key, n in evidence if key],
            )
        )

    def walk(self, root):
        if root is None:
            return
        stack = [root]
        while stack:
            self.visits += 1
            if self.visits > MAX_VISITS or len(self.pending) >= MAX_CALLS:
                raise OverflowError
            node = stack.pop()
            if node.type in NESTED:
                continue
            yield node
            stack.extend(reversed(node.named_children))

    def parse(self):
        parsers = {}
        for i, f in enumerate(self.files):
            lang = f["lang"]
            if lang not in parsers:
                parsers[lang] = parser_for(lang)
            if not parsers[lang]:
                continue
            tree = parsers[lang].parse("\n".join(f["lines"]).encode("utf-8"))
            if tree.root_node.has_error:
                continue
            self.lines = {}
            self.methods = {}
            for c in self.by_file[i]:
                if c["fn"]:
                    self.methods[(c["name"], c["start"])] = c["id"]
                for n in range(c["start"], c["end"] + 1):
                    self.lines[n] = c["id"]
            try:
                if lang == "Java":
                    self.java(tree.root_node)
                else:
                    self.local_functions(i, tree.root_node)
            except OverflowError:
                self.limited = True
                break
        if self.limited:
            # Partial symbol tables cannot prove uniqueness.
            self.edges.clear()
            return
        for src, n, owner, name, arity, column in self.pending:
            dst = self.defs.get((owner, name, arity), [])
            if len(dst) == 1:
                self.link(src, dst[0], n, "方法调用", byte_column=column)
            elif not dst and owner in self.implementations:
                impls = self.implementations[owner]
                if len(impls) == 1:
                    impl = next(iter(impls))
                    candidates = self.defs.get((impl, name, arity), [])
                    if len(candidates) == 1:
                        self.link(
                            src, candidates[0], n, "接口实现", inferred=True, byte_column=column
                        )
                else:
                    self.skipped.add(src)
            elif len(dst) > 1:
                self.skipped.add(src)
        self.stream_links()
        for topic, src, n, arg_src, arg_n in self.sends:
            listeners = self.topics.get(topic, [])
            if len(listeners) == 1:
                dst, via = listeners[0]
                evidence = [via]
                if n != arg_n:
                    evidence.insert(0, (arg_src, arg_n))
                if len(self.constants.get(topic, [])) == 1:
                    evidence.append(self.constants[topic][0])
                self.link(src, dst, n, "同主题订阅", "event", True, evidence)
            elif len(listeners) > 1:
                self.skipped.add(src)
        for links in self.edges.values():
            links.sort(key=lambda e: e["line"])

    def local_functions(self, index, root):
        # Python and JS/TS: unqualified calls to top-level functions in this file only.
        owner = ("module", index)
        for decl in root.named_children:
            node = field(decl, "definition") or field(decl, "declaration") or decl
            if node.type not in DECL:
                continue
            name = text(field(node, "name"))
            src = self.methods.get((name, line(node))) or self.methods.get((name, line(decl)))
            if not src:
                continue
            self.defs[(owner, name, None)].append(src)
            args = field(node, "parameters")
            shadow = set(re.findall(r"\w+", text(args)))
            calls = []
            for sub in self.walk(field(node, "body")):
                if sub.type in {
                    "assignment",
                    "variable_declarator",
                    "augmented_assignment",
                    "for_statement",
                }:
                    shadow.add(text(field(sub, "left") or field(sub, "name")))
                if sub.type in {"call", "call_expression"}:
                    ident = field(sub, "function")
                    if ident and ident.type == "identifier":
                        calls.append((line(ident), text(ident)))
            for n, callee in calls:
                if callee not in shadow:
                    self.pending.append((self.site(src, n), n, owner, callee, None, None))

    def java(self, root):
        package = ""
        imports = {}
        for statement in root.named_children:
            if statement.type == "package_declaration":
                package = text(statement.named_children[-1]) + "."
            if statement.type == "import_declaration":
                symbol = text(statement.named_children[0])
                if symbol:
                    imports[symbol.split(".")[-1]] = symbol

        def qualify(name):
            if "." in name:
                return name
            return imports.get(name, package + name)

        for cls in root.named_children:
            if cls.type not in {"class_declaration", "record_declaration"}:
                continue
            owner = package + text(field(cls, "name"))
            interfaces = field(cls, "interfaces")
            if interfaces:
                for types in children(interfaces):
                    for inter in children(types):
                        self.implementations[qualify(simple_type(inter))].add(owner)
            members = children(field(cls, "body"))
            types = {}
            scripts = defaultdict(list)
            aliases = {}
            for member in members:
                if member.type == "field_declaration":
                    mods = next((c for c in member.named_children if c.type == "modifiers"), None)
                    is_constant = (
                        mods
                        and {"static", "final"} <= {c.type for c in mods.children}
                        and simple_type(field(member, "type")) == "String"
                    )
                    for var in children(member):
                        if var.type == "variable_declarator":
                            varname = text(field(var, "name"))
                            types[varname] = simple_type(field(member, "type"))
                            if is_constant:
                                value = field(var, "value")
                                via = (self.lines.get(line(var)), line(var))
                                if value and value.type == "string_literal":
                                    self.constants[owner + "." + varname].append(via)
                                elif value and value.type == "field_access":
                                    aliases[varname] = (self.topic(value, qualify), via)
                if member.type == "static_initializer":
                    for call in self.walk(member):
                        if (
                            call.type != "method_invocation"
                            or text(field(call, "name")) != "setLocation"
                        ):
                            continue
                        resource = re.fullmatch(
                            r'\(\s*new\s+ClassPathResource\(\s*"([^"\\]+\.lua)"\s*\)\s*\)',
                            text(field(call, "arguments")),
                        )
                        if resource:
                            scripts[receiver(call)].append((resource[1].lstrip("/"), line(call)))
            topic = None
            modifiers = next((c for c in cls.named_children if c.type == "modifiers"), None)
            for tag in children(modifiers):
                if text(field(tag, "name")) != "RocketMQMessageListener":
                    continue
                for kv in children(field(tag, "arguments")):
                    if text(field(kv, "key")) == "topic":
                        topic = (self.topic(field(kv, "value"), qualify), line(kv))
            for member in members:
                if member.type != "method_declaration" or not field(member, "body"):
                    continue
                name = text(field(member, "name"))
                src = self.methods.get((name, line(member)))
                if not src:
                    continue
                params = children(field(member, "parameters"))
                self.defs[(owner, name, len(params))].append(src)
                if name == "onMessage" and topic and topic[0] and len(params) == 1:
                    self.topics[topic[0]].append((src, (self.lines.get(topic[1]), topic[1])))
                locals_ = {text(field(p, "name")): simple_type(field(p, "type")) for p in params}
                self.java_calls(member, src, owner, types, locals_, scripts, qualify, aliases)

    @staticmethod
    def topic(value, qualify):
        if not value:
            return None
        if value.type == "string_literal" and re.fullmatch(r'"[\w.-]+"', text(value)):
            return text(value)
        if value.type == "field_access" and field(value, "object").type == "identifier":
            return qualify(text(field(value, "object"))) + "." + text(field(value, "field"))
        return None

    def java_calls(self, method, method_ref, owner, fields, locals_, scripts, qualify, aliases):
        for call in self.walk(field(method, "body")):
            if call.type in {"local_variable_declaration", "enhanced_for_statement"}:
                for var in children(call):
                    if var.type == "variable_declarator":
                        varname = text(field(var, "name"))
                        locals_[varname] = simple_type(field(call, "type"))
                if call.type == "enhanced_for_statement":
                    locals_[text(field(call, "name"))] = simple_type(field(call, "type"))
            if call.type != "method_invocation":
                continue
            method_name = field(call, "name")
            name = text(method_name)
            n = line(method_name)
            src = self.site(method_ref, n)
            obj = field(call, "object")
            key = receiver(call)
            args = children(field(call, "arguments"))
            if not src:
                continue
            if (
                name == "read"
                and obj
                and obj.type == "method_invocation"
                and text(field(obj, "name")) == "opsForStream"
                and locals_.get(receiver(obj), fields.get(receiver(obj)))
                in {"StringRedisTemplate", "RedisTemplate", "RedisOperations"}
            ):
                self.register_stream(src, args, aliases, locals_)
            if not obj or obj.type == "this":
                target = owner
                declared = ""
            elif obj.type == "identifier" or (
                obj.type == "field_access" and text(obj).startswith("this.")
            ):
                declared = (
                    fields.get(key)
                    if obj.type == "field_access"
                    else locals_.get(key, fields.get(key))
                )
                if not declared and (not key or not key[0].isupper()):
                    continue
                target = qualify(declared or key)
            else:
                continue
            self.pending.append((src, n, target, name, len(args), method_name.start_point.column))
            if not args:
                continue
            if name == "execute" and declared in {
                "StringRedisTemplate",
                "RedisTemplate",
                "RedisOperations",
            }:
                arg = text(args[0]).removeprefix("this.")
                binds = scripts.get(arg, [])
                if (
                    len(binds) == 1
                    and arg not in locals_
                    and fields.get(arg) in {"DefaultRedisScript", "RedisScript"}
                ):
                    path, binding = binds[0]
                    refs = self.scripts.get(path, [])
                    if len(refs) == 1:
                        via = [(self.lines.get(binding), binding)]
                        if line(args[0]) != n:
                            via.append((self.site(method_ref, line(args[0])), line(args[0])))
                        self.link(src, refs[0], n, "执行 Lua 脚本", "script", evidence=via)
                        self.key_lists[refs[0]].append(self.keys(args, locals_, qualify))
                    elif len(refs) > 1:
                        self.skipped.add(src)
            if name in {"syncSend", "asyncSend", "sendOneWay"} and declared == "RocketMQTemplate":
                topic = self.topic(args[0], qualify)
                if topic:
                    self.sends.append(
                        (topic, src, n, self.site(method_ref, line(args[0])), line(args[0]))
                    )

    def keys(self, args, locals_, qualify):
        # The Lua KEYS table is one-based. Only accept a visible, positional list.
        if len(args) < 2 or args[1].type != "method_invocation":
            return {}
        call = args[1]
        if (receiver(call), text(field(call, "name"))) not in {
            ("Arrays", "asList"),
            ("List", "of"),
        }:
            return {}
        keys = {}
        for i, k in enumerate(children(field(call, "arguments")), 1):
            if k.type == "field_access":
                symbol = self.topic(k, qualify)
            elif k.type == "identifier" and text(k) not in locals_:
                symbol = qualify(text(k))
            else:
                continue
            if symbol:
                keys[i] = (symbol, (self.lines.get(line(k)), line(k)))
        return keys

    def register_stream(self, src, args, aliases, locals_):
        for expr in args:
            if (
                expr.type != "method_invocation"
                or receiver(expr) != "StreamOffset"
                or text(field(expr, "name")) != "create"
            ):
                continue
            values = children(field(expr, "arguments"))
            if not values:
                continue
            key = text(values[0])
            if key in aliases and key not in locals_:
                symbol, alias = aliases[key]
                self.streams[symbol].append((src, alias, (self.lines.get(line(expr)), line(expr))))

    def stream_links(self):
        # Only connect an exact XADD key index to the very same static Java
        # constant and one concrete StreamOffset. No substring or key-name guesses.
        for ref, bindings in self.key_lists.items():
            if len(bindings) != 1:
                continue
            file = self.files[self.parts[ref]["file"]]
            lines = file["lines"]
            if len(lines) > 54 or any(re.search(r"\[=*\[|\\\s*$", row) for row in lines):
                continue
            for n, raw in enumerate(lines, 1):
                match = re.match(
                    r"""\s*redis\.call\(\s*(['"])xadd\1\s*,\s*KEYS\[(\d{1,3})\]\s*,""", raw, re.I
                )
                if not match:
                    continue
                slot = int(match[2])
                if slot not in bindings[0]:
                    continue
                symbol, via = bindings[0][slot]
                const = self.constants.get(symbol, [])
                readers = self.streams.get(symbol, [])
                if len(const) != 1 or len(readers) != 1:
                    continue
                dest, alias, use = readers[0]
                if not all(k for k, _ in [via, const[0], alias, use]):
                    continue
                self.link(
                    ref, dest, n, "同一 Stream 读写", "event", True, [via, const[0], alias, use]
                )


def build_trace(data, ref, depth=3):
    """Return bounded breadth-first outgoing edges and direct incoming call sites."""
    graph = Graph(data)
    if ref not in graph.parts:
        raise KeyError(ref)
    graph.parse()
    depth = min(8, max(1, int(depth)))
    queue = deque([(ref, 0)])
    seen = {ref}
    edges = []
    notes = []
    while queue and len(edges) < MAX_EDGES:
        source, level = queue.popleft()
        for edge in graph.edges.get(source, []):
            if len(edges) == MAX_EDGES:
                break
            edges.append(dict(edge, depth=level + 1))
            target = edge["target"]
            if target not in seen and level + 1 < depth:
                queue.append((target, level + 1))
                seen.add(target)
    callers = [
        dict(edge, depth=1)
        for group in graph.edges.values()
        for edge in group
        if edge["target"] == ref
    ]
    if graph.limited:
        notes.append("静态分析超过处理上限，为避免漏掉同名实现，已省略本次连线。")
    elif not edges and not callers:
        notes.append("当前快照中没有可确认的调用位置。外部依赖、框架回调和动态调用可能缺失。")
    if graph.skipped & seen:
        notes.append("已略过存在同名重载或多个候选实现的调用。")
    if len(edges) >= MAX_EDGES or len(callers) > MAX_EDGES:
        notes.append(f"每个方向最多显示 {MAX_EDGES} 处，点击节点可继续追踪。")
    if any(e["kind"] == "event" for e in edges + callers):
        notes.append("消息连线按相同主题或 Stream 键推断，实际投递或消费结果需要运行记录验证。")
    if any(e["confidence"] == "inferred" and e["kind"] == "call" for e in edges + callers):
        notes.append("接口按快照内唯一实现匹配，运行时注入对象可能不同。")
    notes.append("按源码中的调用位置展示，分支可能互斥，顺序不代表实际执行顺序。")
    return dict(ref=ref, edges=edges, callers=callers[:MAX_EDGES], notes=notes)
