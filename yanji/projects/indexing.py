"""In-memory, read-only GitHub snapshots. No checkout, hooks, build or dependency install."""

import io
import os
import re
import stat
import zipfile
from collections import Counter
from pathlib import PurePosixPath
from urllib.parse import quote

import httpx

from yanji.retrieval import rank

LIMIT = 28 * 1024**2
MAX_SOURCE = 4 * 1024**2
LANG = {
    ".java": "Java",
    ".py": "Python",
    ".ts": "TypeScript",
    ".tsx": "TSX",
    ".js": "JavaScript",
    ".jsx": "JavaScript",
    ".lua": "Lua",
    ".sql": "SQL",
    ".go": "Go",
    ".rs": "Rust",
    ".kt": "Kotlin",
    ".cpp": "C++",
    ".cs": "C#",
    ".vue": "Vue",
}
EXCLUDE = {
    "node_modules",
    "site-packages",
    "target",
    "vendor",
    "out",
    "build",
    "dist",
    "__pycache__",
    "generated",
    "third_party",
    "testdata",
    "coverage",
}
DECL = {
    "method_declaration",
    "constructor_declaration",
    "function_definition",
    "function_declaration",
    "method_definition",
    "generator_function_declaration",
}
SECRET = re.compile(
    r'(?i)(?:password|api[_-]?key|secret|access[_-]?token|private[_-]?key)\s*["\x27]?\s*[:=]\s*["\x27][^"\x27]{4,}|gh[pousr]_[a-zA-Z0-9]{24,}|github_pat_|sk-[\w-]{20,}|-----BEGIN .*PRIVATE KEY'
)


def repo_name(value):
    match = re.fullmatch(
        r"(?:https://github\.com/)?([A-Za-z0-9][\w-]{0,38})/([A-Za-z0-9_.-]{1,100})/?",
        value.strip(),
        re.ASCII,
    )
    if not match or match[2].removesuffix(".git") in ("", ".", ".."):
        raise ValueError("请粘贴公开仓库首页链接，例如 https://github.com/fsqhlg/CityLife")
    return match[1] + "/" + match[2].removesuffix(".git")


def download(repo, progress):
    owner = repo_name(repo)
    proxy = os.getenv("YANJI_GITHUB_PROXY") or None
    # Never inherit credentials, redirects or the model transport.
    with httpx.Client(
        proxy=proxy,
        timeout=30,
        trust_env=False,
        follow_redirects=False,
        headers={"User-Agent": "Yanji-Source-Reader/1"},
    ) as client:
        progress("解析 GitHub 默认分支")
        r = client.get(
            f"https://api.github.com/repos/{owner}/commits/HEAD",
            headers={"Accept": "application/vnd.github.sha"},
        )
        if r.status_code in (403, 429):
            raise ValueError("GitHub 匿名访问已限流，请稍后重试。已有快照仍可使用。")
        if r.status_code != 200:
            raise ValueError("找不到公开仓库，请检查地址、网络或默认分支。")
        sha = r.text.strip() if len(r.content) < 80 else r.json().get("sha")
        if not re.fullmatch(r"[0-9a-f]{40}", sha or ""):
            raise ValueError("GitHub 未返回有效的提交编号")
        progress("读取只读快照 · " + sha[:7])
        data = bytearray()
        with client.stream("GET", f"https://codeload.github.com/{owner}/zip/{sha}") as r:
            if r.status_code != 200:
                raise ValueError("下载源码失败，请稍后重试")
            for block in r.iter_bytes(65536):
                data.extend(block)
                if len(data) > LIMIT:
                    raise ValueError("当前仅支持 28 MiB 以内的仓库压缩包")
    return owner, sha, data


def source_url(repo, sha, path, a, b):
    return f"https://github.com/{repo}/blob/{sha}/{quote(path, safe='/')}#L{a}-L{b}"


def parser_for(lang):
    try:
        from tree_sitter import Language, Parser

        if lang == "Java":
            import tree_sitter_java as mod
        elif lang == "Python":
            import tree_sitter_python as mod
        elif lang == "JavaScript":
            import tree_sitter_javascript as mod
        elif lang in ("TSX", "TypeScript"):
            import tree_sitter_typescript as mod

            return Parser(
                Language(mod.language_tsx() if lang == "TSX" else mod.language_typescript())
            )
        else:
            return None
        return Parser(Language(mod.language()))
    except (ImportError, ValueError):
        return None


def declaration_name(node):
    """Recognize named JS/TS function values as well as conventional declarations."""
    if node.type in DECL:
        return node.child_by_field_name("name")
    if node.type in {"public_field_definition", "field_definition", "variable_declarator"}:
        value = node.child_by_field_name("value")
        if value and value.type in {"arrow_function", "function_expression", "generator_function"}:
            name = node.child_by_field_name("name") or node.child_by_field_name("property")
            if name and name.type in {
                "identifier",
                "property_identifier",
                "private_property_identifier",
            }:
                return name
    return None


def sections(lines, parser, stem):
    """Use real declaration spans, retaining class fields, annotations and other gaps."""
    named = []
    if parser:
        root = parser.parse("\n".join(lines).encode()).root_node
        stack = [root]
        while stack:
            n = stack.pop()
            if (name := declaration_name(n)) is not None:
                if n.type == "method_declaration" and not n.child_by_field_name("body"):
                    continue
                a = n.start_point.row
                if n.parent and n.parent.type == "decorated_definition":
                    a = n.parent.start_point.row
                named.append(
                    (a, n.end_point.row + 1, name.text.decode("utf8", errors="ignore")[:80])
                )
            else:
                stack.extend(reversed(n.named_children))
    spans = []
    prev = 0
    for a, b, method in sorted(named):
        if a > prev:
            spans.append((prev, a, stem, False))
        spans.append((a, b, method, True))
        prev = b
    if prev < len(lines):
        spans.append((prev, len(lines), stem, False))
    for a, b, name, fn in spans:
        for start in range(a, b, 54):
            end = min(start + 54, b)
            part = "\n".join(lines[start:end])
            if not part.strip(" \t\n{};") or (
                not fn
                and named
                and all(
                    not x.strip() or x.lstrip().startswith(("import ", "package ", "/", "*", "}"))
                    for x in lines[start:end]
                )
            ):
                continue
            yield start + 1, end, name, fn and start == a


def analyze(repo, sha, raw):
    files = []
    chunks = []
    parsers = {}
    fn_count = total = considered = read = 0
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            if len(archive.filelist) > 18000:
                raise ValueError("仓库文件数过多，请选择更小的项目")
            if (
                archive.comment
                and re.fullmatch(rb"[0-9a-f]{40}", archive.comment)
                and archive.comment.decode() != sha
            ):
                raise ValueError("压缩包版本与指定的提交不一致")
            entries = sorted(
                archive.infolist(), key=lambda z: ("test" in z.filename.lower(), z.filename)
            )
            for info in entries:
                if info.is_dir() or "/" not in info.filename:
                    continue
                path = info.filename.split("/", 1)[1]
                p = PurePosixPath(path)
                ext = p.suffix.lower()
                if (
                    ext not in LANG
                    or p.is_absolute()
                    or "\\" in path
                    or len(path) > 330
                    or any(ord(c) < 32 for c in path)
                    or any(x.startswith(".") or x.lower() in EXCLUDE for x in p.parts)
                    or p.name.endswith((".min.js", ".d.ts"))
                    or stat.S_ISLNK(info.external_attr >> 16)
                    or (ext == ".sql" and "migration" not in path.lower())
                ):
                    continue
                considered += 1
                if (
                    info.file_size > 180000
                    or info.file_size < 3
                    or read + info.file_size > MAX_SOURCE
                    or len(files) >= 450
                    or len(chunks) > 3400
                ):
                    continue
                read += info.file_size
                code = archive.read(info).decode("utf-8-sig", errors="replace")
                if "\x00" in code or len(max(code.splitlines(), key=len, default="")) > 2200:
                    continue
                lines = ["// [敏感行已隐藏]" if SECRET.search(x) else x for x in code.splitlines()]
                lang = LANG[ext]
                if lang not in parsers:
                    parsers[lang] = parser_for(lang)
                spans = list(sections(lines, parsers[lang], p.stem))
                if not spans:
                    continue
                f = len(files)
                files.append(
                    {
                        "path": path,
                        "lang": lang,
                        "lines": lines,
                        "syntax": parsers[lang] is not None,
                    }
                )
                total += len(lines)
                for a, b, name, fn in spans:
                    fn_count += int(fn)
                    chunks.append(
                        {
                            "id": "S" + str(len(chunks) + 1),
                            "file": f,
                            "name": name,
                            "start": a,
                            "end": b,
                            "fn": fn,
                        }
                    )
    except (zipfile.BadZipFile, RuntimeError, EOFError) as exc:
        raise ValueError("无法读取 GitHub 源码压缩包") from exc
    if not chunks:
        raise ValueError("没有找到可读取的源码文件，请选择包含 Java、Python 等源码的小型仓库")
    return {
        "repo": repo,
        "sha": sha,
        "files": files,
        "chunks": chunks,
        "lines": total,
        "functions": fn_count,
        "languages": Counter(f["lang"] for f in files),
        "skipped": considered - len(files),
        "parsed": sum(f["syntax"] for f in files),
    }


def words(text):
    return re.sub(r"([a-z])([A-Z])", r"\1 \2", text.replace("_", " "))


class Sources:
    def __init__(self, snapshot):
        self.data = snapshot
        self.parts = {c["id"]: c for c in snapshot["chunks"]}
        self.docs = []
        for key, c in self.parts.items():
            base = self.filename(key)
            name = base + " " + c["name"]
            body = self.body(key)[:6300]
            self.docs.append(
                dict(key=key, title=name + " " + words(name), text=body + " " + words(body))
            )

    def filename(self, key):
        return self.data["files"][self.parts[key]["file"]]["path"].split("/")[-1]

    def body(self, key):
        c = self.parts[key]
        return "\n".join(self.data["files"][c["file"]]["lines"][c["start"] - 1 : c["end"]])

    def label(self, key):
        c = self.parts[key]
        return f"{key} {self.filename(key)} {c['name']} L{c['start']}-{c['end']}"

    def outline(self, query):
        order = self.search([query], 16)
        order.extend(
            k
            for k, c in self.parts.items()
            if k not in order and (c["fn"] or self.filename(k).endswith((".lua", ".sql")))
        )
        order.extend(k for k in self.parts if k not in order)
        return "\n".join(self.label(k) for k in order[:150])[:6800]

    def search(self, queries, limit=12):
        groups = []
        for q in queries[:7]:
            if not q.strip():
                continue
            query = q + " " + words(q)
            direct = [
                k
                for k, c in self.parts.items()
                if q.lower() in (c["name"].lower(), self.filename(k).lower())
            ]
            results = [d["key"] for d in rank(self.docs, query)]
            groups.append(list(dict.fromkeys(direct + results)))
        top = []
        for i in range(limit):
            for g in groups:
                if len(g) > i and g[i] not in top:
                    top.append(g[i])
                if len(top) >= limit:
                    return top
        return top

    def context(self, ids, chars=12500):
        valid = []
        buf = ""
        for key in dict.fromkeys(ids):
            if key not in self.parts:
                continue
            fragment = self.body(key)
            label = self.label(key)
            if len(fragment) > 3500:
                fragment = fragment[:3500] + "\n…(节选)"
            item = f"\n--- {label} ---\n{fragment}\n"
            if len(buf) + len(item) > chars:
                continue
            valid.append(key)
            buf += item
        return valid, buf
