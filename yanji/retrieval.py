"""Small-corpus BM25. Keep candidate discovery separate from reading evidence."""

import math
import re
import unicodedata
from collections import Counter
from urllib.parse import urlsplit

from .contracts import MAX_CANDIDATES, fingerprint

STOP = {
    "什么",
    "怎么",
    "为何",
    "没有",
    "有没",
    "是不是",
    "问题",
    "回答",
    "能否",
    "如何",
    "可以",
    "哪些",
    "一个",
    "这个",
    "怎样",
    "进行",
    "需要",
    "一般",
    "是否",
    "之间",
    "the",
    "and",
    "what",
    "how",
    "for",
    "with",
    "are",
    "can",
    "to",
    "a",
    "is",
    "agent",
    "agents",
}
SYNONYMS = {
    "断点续跑": "中断 恢复 检查点",
    "断点续传": "恢复 检查点",
    "上下文爆炸": "上下文 压缩 预算",
    "断电": "崩溃 恢复",
    "宕机": "崩溃 恢复 检查点",
    "重复扣款": "幂等 重试 副作用",
    "幻觉": "评测 人工复核",
    "function calling": "工具调用 函数调用",
    "tool calling": "工具调用",
    "prompt injection": "提示词注入 工具权限",
    "context engineering": "上下文工程 压缩",
    "durable execution": "持久化执行 恢复",
    "memory": "记忆",
    "idempotency": "幂等",
    "observability": "链路追踪",
    "rag": "检索 BM25",
}


def terms(text):
    text = unicodedata.normalize("NFKC", text).lower()
    return [
        x
        for x in re.findall(r"[a-z0-9]+", text) + re.findall(r"(?=([一-鿿]{2}))", text)
        if x not in STOP and len(x) > 1
    ]


def alternative(query):
    return " ".join(
        dict.fromkeys(value for key, value in SYNONYMS.items() if key in query.lower())
    )[:180]


def rank(docs, query):
    """Title gets extra weight. k1=1.2, b=0.75, ties retain source order."""
    tokens = set(terms(query))
    if not tokens or not docs:
        return []
    tf = [Counter(terms(d["title"]) * 2 + terms(d["text"])) for d in docs]
    df = Counter(t for counts in tf for t in tokens.intersection(counts))
    n = len(tf)
    avg = sum(map(Counter.total, tf)) / n or 1
    scores = []
    for doc, counts in zip(docs, tf, strict=True):
        norm = 1.2 * (0.25 + 0.75 * counts.total() / avg)
        score = sum(
            math.log1p((n - df[t] + 0.5) / (df[t] + 0.5)) * 2.2 * counts[t] / (counts[t] + norm)
            for t in sorted(tokens)
            if counts[t]
        )
        if score:
            scores.append((score, doc))
    # A weak single shared bigram should not fill a report with unrelated excerpts.
    floor = max((score for score, _ in scores), default=0) * 0.45
    return [d for score, d in sorted(scores, key=lambda pair: -pair[0]) if score >= floor]


def chunks(notes):
    """Overlapping windows with offsets into a user-provided plain-text note."""
    documents = []
    for note in notes:
        uri = "urn:yanji:" + fingerprint(note.text)
        for start in range(0, len(note.text), 450):
            documents.append(
                dict(title=note.title, url=uri, offset=start, text=note.text[start : start + 550])
            )
            if start + 550 >= len(note.text):
                break
    return documents


def valid_link(url):
    if (
        not isinstance(url, str)
        or len(url) > 600
        or any(c.isspace() or ord(c) < 32 or c in "\\<>" for c in url)
    ):
        return False
    if re.fullmatch("urn:yanji:[0-9a-f]{64}", url):
        return True
    try:
        u = urlsplit(url)
        return (
            u.scheme == "https"
            and bool(u.hostname)
            and u.username is None
            and u.port in (443, None)
        )
    except ValueError:
        return False


def add_candidates(state, docs, origin):
    """Assign stable host IDs; a repeated URL never counts as an extra source."""
    items = state["candidates"]
    urls = {(d["url"], d.get("offset", 0)) for d in items}
    texts = {d["text"] for d in items}
    added = []
    for raw in docs:
        if len(added) >= 6 or len(items) >= MAX_CANDIDATES:
            break
        title, text, link = (raw[k] for k in ("title", "text", "url"))
        offset = raw.get("offset", 0)
        if (
            not title.strip()
            or not text.strip()
            or not valid_link(link)
            or (link, offset) in urls
            or text in texts
        ):
            continue
        info = dict(title=title[:180], text=text[:6000], url=link, offset=offset)
        doc = dict(info, id="D" + str(len(items) + 1), origin=origin, digest=fingerprint(info))
        items.append(doc)
        added.append(doc["id"])
        urls.add((link, offset))
        texts.add(text)
    return added


def excerpt(doc, question, size=340):
    """Pick a verbatim contiguous window; offsets refer to the normalized snapshot."""
    text = doc["text"]
    if len(text) <= size:
        start = 0
    else:
        words = set(terms(question))
        starts = {0, len(text) - size, *range(0, len(text) - size, max(1, size // 3))}
        starts.update(
            m.end() for m in re.finditer(r"[。！？]|\.\s+", text) if m.end() + size <= len(text)
        )
        start = max(
            sorted(starts), key=lambda i: len(words.intersection(terms(text[i : i + size])))
        )
    end = min(len(text), start + size)
    if end < len(text):
        ends = [
            m.end()
            for m in re.finditer(r"[。！？]|\.(?=\s)", text[start : end + 1])
            if size * 0.65 < m.end() <= size
        ]
        if ends:
            end = start + ends[-1]
    return {**doc, "text": text[start:end], "start": start, "end": end}


def broaden(question, documents, visited, tried):
    """Extract an unused phrase from the question that occurs in an unseen document.

    Local only. No model-generated text or document content may become a network query.
    """
    tokens = set(terms(question))
    if not tokens:
        return None
    phrases = {}
    for doc in documents:
        if doc["url"] in visited:
            continue
        haystack = (doc["title"] + " " + doc["text"]).casefold()
        for word in re.findall(r"[a-z0-9]+|[一-鿿]+", question.lower()):
            if word.isascii():
                candidates = [word]
            else:
                candidates = (
                    word[i : i + width]
                    for width in range(2, min(9, len(word) + 1))
                    for i in range(len(word) - width + 1)
                )
            for term in candidates:
                if term not in tried and term in haystack and tokens.intersection(terms(term)):
                    phrases[term] = phrases.get(term, 0) + 1
    if phrases:
        return max(
            phrases,
            key=lambda term: (min(len(term), 8), phrases[term], -question.lower().find(term)),
        )
    return None
