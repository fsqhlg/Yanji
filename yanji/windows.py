"""Keep matching text and numeric literals across note, read and prompt boundaries."""

import re
from itertools import pairwise

from .contracts import Unavailable, fingerprint
from .retrieval import chunks, excerpt, terms

# Match the original code points. Normalization before slicing would change offsets.
NUMBER = re.compile(r"[+＋－-]?\d+(?:[.,．，]\d+)*[%％]?")
UNIT = r"(?:毫升|升|立方米|平方米|千米|厘米|毫米|米|千克|公斤|毫克|克|吨|万元|元|小时|分钟|秒|工作日|天|个月|年|次|人)"
MEASURE = re.compile(
    rf"(?P<value>{NUMBER.pattern})(?:[ \t　]*(?P<unit>{UNIT}(?:[ \t　]*[/／][ \t　]*{UNIT})?))?"
)
SCOPE = re.compile(r"\s*(?:本(?:条|规定|标准))?(?:仅适用于|只适用于|仅限|不适用于|不包括|不含)")
RETIRED = re.compile(r"已废止|已作废|已失效")
CURRENT = re.compile(r"现行|新版.{0,18}生效")
SENTENCE = re.compile(r"[^。！？；\n]+[。！？；]?")


def linked_sentences(text):
    """Pairs with an explicit adjacent restriction or change of version."""
    for left, right in pairwise(SENTENCE.finditer(text)):
        a, b = left.group(), right.group()
        if SCOPE.match(b) and NUMBER.search(a):
            yield left, right, "scope"
        elif (RETIRED.search(a) and CURRENT.search(b)) or (RETIRED.search(b) and CURRENT.search(a)):
            yield left, right, "revision"


def _crossing(text, point):
    if 0 < point < len(text):
        for match in MEASURE.finditer(text):
            if match.start() >= point:
                break
            if match.end() > point:
                return match.span()
    return None


def inner_bounds(text, lo, hi):
    """Trim an existing range inward without showing any previously omitted text."""
    left = _crossing(text, lo)
    right = _crossing(text, hi)
    return left[1] if left else lo, right[0] if right else hi


def note_chunks(notes):
    # Existing note chunks overlap. At either seam drop only the incomplete number.
    documents = []
    for note in notes:
        # Scan each note once, even when the upload yields dozens of chunks.
        split = {
            i: m.span() for m in MEASURE.finditer(note.text) for i in range(m.start() + 1, m.end())
        }
        for doc in chunks([note]):
            lo = doc["offset"]
            hi = lo + len(doc["text"])
            if lo in split:
                lo = split[lo][1]
            if hi in split:
                hi = split[hi][0]
            if lo < hi:
                documents.append({**doc, "offset": lo, "text": note.text[lo:hi]})
    return documents


def _matched_bounds(text, question, width):
    """Don't let sentence trimming discard the terms that won the window."""
    scored = excerpt({"text": text}, question, width)
    lo, hi = scored["start"], scored["end"]
    raw_end = min(len(text), lo + width)
    if hi == raw_end:
        return lo, hi
    hits = set(terms(question)).intersection(terms(text[lo:raw_end]))
    if hits.issubset(terms(text[lo:hi])):
        return lo, hi
    # Prefer the complete sentence if shifting right keeps every original hit.
    stop = re.search(r"[。！？]|\.(?=\s)", text[hi:])
    end = hi + stop.end() if stop else len(text)
    start = max(lo, end - width)
    if start <= hi and hits.issubset(terms(text[start:end])):
        return start, end
    return lo, raw_end


def window(doc, question, width=340, *, scoring_text=None):
    """Slide the selected range to include a split value, keeping the size bound."""
    text = doc["text"]
    scored = text if scoring_text is None else scoring_text
    lo, hi = _matched_bounds(scored, question, width)
    if len(text) > width:
        for first, last, _ in linked_sentences(text):
            a, b = first.start(), last.end()
            if b <= lo or a >= hi or b - a > width or (lo <= a and b <= hi):
                continue
            # Move only enough to keep the pair, without trading away other query hits.
            words = set(terms(question))
            hits = words.intersection(terms(scored[lo:hi]))
            start = min(a, max(lo, b - width))
            if hits.intersection(terms(scored[a:b])) and hits.issubset(
                terms(scored[start : start + width])
            ):
                lo, hi = start, min(len(text), start + width)
                break
    left = _crossing(text, lo)
    right = _crossing(text, hi)
    if right and right[1] - right[0] <= width:
        # Keep a short trailing unit when possible.
        hi = min(len(text), right[1] + min(4, width - (right[1] - right[0])))
        lo = max(0, hi - width)
    elif left and left[1] - left[0] <= width:
        lo = left[0]
        hi = min(len(text), lo + width)
    if left or right:
        # Moving the opposite edge may itself cut another number.
        lo, hi = inner_bounds(text, lo, hi)
        if lo >= hi:
            raise Unavailable("数值长度超出可用证据窗口，已停止截取。")
    return {**doc, "text": text[lo:hi], "start": lo, "end": hi}


def visible_evidence(evidence, spans, candidates=()):
    """Clip inward on original snapshots, including reads saved by an older worker."""
    originals = {d["id"]: d["text"] for d in candidates}
    shown = []
    for doc in evidence:
        ref = doc["id"]
        if spans is not None and ref not in spans:
            continue
        lo, hi = (0, len(doc["text"])) if spans is None else spans[ref]
        origin = originals.get(ref, doc["text"])
        start = doc.get("start", 0) if ref in originals else 0
        lo, hi = inner_bounds(origin, start + lo, start + hi)
        shown.append({**doc, "text": doc["text"][lo - start : hi - start] if lo < hi else ""})
    return shown


def evidence_digest(spans, entries):
    """Bind order, positions and the actual text in the model payload."""
    return fingerprint([spans, [[e["id"], e["text"]] for e in entries]])


def matches_request(ctx, evidence):
    """Rebuild exact slices, without the extra inward trimming used for authorization."""
    spans = ctx.get("spans")
    if not isinstance(spans, dict) or len(spans) != len(evidence):
        return False
    entries = []
    for doc in evidence:
        pair = spans.get(doc["id"])
        if not isinstance(pair, list) or len(pair) != 2 or any(type(i) is not int for i in pair):
            return False
        lo, hi = pair
        if not 0 <= lo < hi <= len(doc["text"]):
            return False
        entries.append({"id": doc["id"], "text": doc["text"][lo:hi]})
    return ctx.get("evidence_digest") == evidence_digest(spans, entries)
