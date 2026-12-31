"""Conservative checks for literal Chinese field lookups in user-supplied notes.

A match is a reason to defer, not a general semantic entailment test. No calls to a judge.
"""

import re
import unicodedata

from .retrieval import terms
from .windows import (
    CURRENT,
    MEASURE,
    NUMBER,
    RETIRED,
    SCOPE,
    SENTENCE,
    UNIT,
    linked_sentences,
    visible_evidence,
)

FIELD = re.compile(r"的([一-鿿]{2,12}?)(?:是什么|是多少|为多少)$")
QUANTIFIED = re.compile(r"(?:几|多少)[一-鿿]{0,3}的([一-鿿]{2,12})$")
VALUE = re.compile(r"(?<![\w.])" + NUMBER.pattern, re.ASCII)
SENTENCES = re.compile(r"[。!?；;\n]|(?<!\d)\.(?=\s)")


def normalized(text):
    return unicodedata.normalize("NFKC", text).casefold().strip()


def conflicts(question, sources):
    """Only identical, topical clauses, one value per clause and independent document IDs."""
    if not re.search("几|多少|多长", question):
        return None
    topic = set(terms(question))
    seen = {}
    for e in sources:
        for clause in re.split(r"[。!?；;\n]|(?<!\d),|,(?!\d)", normalized(e["text"])):
            values = VALUE.findall(clause)
            pattern = re.sub(r"\s+", "", VALUE.sub("#", clause))
            if len(values) != 1 or len(pattern) < 6 or len(topic.intersection(terms(pattern))) < 2:
                continue
            other = seen.get(pattern)
            if other and other[0] != values[0] and other[1]["url"] != e["url"]:
                return {
                    "check": "conflicting_values",
                    "reason": "conflict",
                    "refs": [other[1]["id"], e["id"]],
                    "detail": "两个出处的同一表述给出了不同数值，请核对生效版本。",
                }
            seen.setdefault(pattern, (values[0], e))
    return None


def clauses(text, key):
    # Split parallel labels (维修费未定，停车费为 8 元), but keep a continuation
    # (维修费按次收取，每次 5 元) and a thousands separator in the same clause.
    parallel = r"[,、](?=\s*[一-鿿]{1,12}" + key[-1] + r"(?:\s|为|是|按|每|[:\d]))"
    for sentence in SENTENCES.split(normalized(text)):
        yield from re.split(parallel, sentence)


def _units(part):
    """Keep a rate denominator with its value. No implicit conversions."""
    for match in MEASURE.finditer(part):
        unit = re.sub(r"\s+", "", match["unit"] or "")
        per = re.search(rf"每({UNIT})\s*$", part[: match.start()])
        if unit and ((per and "/" in unit) or part[match.end() :].lstrip().startswith("/")):
            # Never silently discard a second rate denominator.
            unit = None
        elif per and unit:
            unit += "/" + per[1]
        yield match["value"], unit


def _same_fact(source, fact, label, question):
    """Permit aliases only in an isolated affirmative field/value statement."""

    def parse(text):
        text = re.sub(r"\s+", "", text.rstrip("。!?;"))
        subject, field, rest = text.rpartition(label)
        if not field or not re.fullmatch(rf"(?:为|是|:)?(?:每{UNIT})?{MEASURE.pattern}", rest):
            return None
        value, unit = next(_units(rest))
        if not unit:
            return None
        return subject, value, unit.replace("公斤", "千克")

    original, proposal = parse(source), parse(fact)
    if not original or not proposal or original[1:] != proposal[1:]:
        return False
    # Dropping the exact subject of the question is safe for ordinary lookups.
    # A suffix is not enough (非会员 vs 会员), nor can a rate prefix disappear.
    owner = original[0]
    if owner == proposal[0]:
        return True
    request = re.split(r"[,。:;]", question)[-1].strip()
    return (
        not proposal[0]
        and owner.endswith("的")
        and "每" not in owner
        and request.startswith(owner + label)
    )


def _keeps_scope(source, condition, claim, label, question, *, strict_fact=False):
    # Keep the exact audience. A second qualification could reverse or enlarge it.
    parts = [p.strip() for p in re.split(r"[。!?;\n]|(?<!\d),|,(?!\d)", claim) if p.strip()]
    if len(parts) != 2:
        return False
    condition = condition.rstrip("。!?;")
    if not strict_fact and condition in parts:
        return True
    exclusive = ("仅适用于", "只适用于", "仅限于")
    alternatives = {condition}
    for prefix in exclusive:
        if condition.startswith(prefix):
            alternatives = {p + condition[len(prefix) :] for p in exclusive}
            break
    if condition.startswith("不适用于"):
        alternatives.add(condition.removeprefix("不适用于") + "不在适用范围内")
    return any(
        p in alternatives and _same_fact(source, parts[1 - i], label, question)
        for i, p in enumerate(parts)
    )


def _current_claim(active, claim, label, question, *, strict_fact=False):
    if RETIRED.search(claim) or re.search("旧版|失效前|废止前|即将|尚未|不再|并非", claim):
        return False
    tag = re.match(r"^(?:按|依据|根据)?(?:当前有效的?版本|目前生效的规定|现行版本?)[,:]\s*", claim)
    if tag:
        statement = re.sub(r"^现行版(?:本)?(?:规定)?[:，,]?\s*", "", active)
        if _same_fact(statement, claim[tag.end() :], label, question):
            return True
    if strict_fact:
        return False
    # Don't borrow a marker from an unrelated sentence.
    for part in re.split(r"[。!?;\n]", claim):
        if label not in part or not VALUE.search(part):
            continue
        if re.match(r"^(?:按|依据|根据)?现行(?:版本?|规定|标准)[,:]", part):
            return True
        if any(label in p and CURRENT.search(p) for p in part.split(",")):
            return True
        if any(year in active for year in re.findall(r"\d{4}\s*年", part)):
            return True
    return False


def _bound_facts(text):
    """Keep raw offsets for vetoes and the complete qualifier for equivalence checks."""
    for first, last, kind in linked_sentences(text):
        yield first.start(), last.end(), kind, normalized(first.group()), normalized(last.group())
    for match in SENTENCE.finditer(text):
        parts = re.split(r"(?<!\d),|,(?!\d)", normalized(match.group()))
        if len(parts) < 2:
            continue
        for index, part in enumerate(parts):
            # A parallel field such as 不含税单价为 20 元 is not a condition.
            if SCOPE.match(part) and not (
                part.strip().startswith("不含")
                and re.search(r"(?:为|是|:)\s*" + NUMBER.pattern, part)
            ):
                statement = ",".join(parts[:index] + parts[index + 1 :]).strip()
                yield match.start(), match.end(), "scope", statement, part.strip()


def _paired_fact(text, claim, label, question):
    """A unit alias plus a qualification must be supported together by one visible pair."""
    for _, _, kind, a, b in _bound_facts(text):
        if kind == "scope":
            if _keeps_scope(a, b, claim, label, question, strict_fact=True):
                return True
        elif label in a and label in b:
            active = b if RETIRED.search(a) else a
            if _current_claim(active, claim, label, question, strict_fact=True):
                return True
    return False


def _subject_gap(text, start, end, question, label, measures):
    """Check explicit opposite subjects without treating unrelated clipping as a veto."""
    request = re.split(r"[,。:;]", question)[-1].strip()
    owner = request.partition(label)[0].removesuffix("的")

    def relevant(pairs):
        return {(v, (unit or "").replace("公斤", "千克")) for v, unit in pairs}

    wanted = relevant(measures)
    direct, opposite = set(), set()
    for match in SENTENCE.finditer(text):
        lo, hi = max(match.start(), start), min(match.end(), end)
        if lo >= hi:
            continue
        visible = normalized(text[lo:hi])
        if label not in visible or not wanted.intersection(relevant(_units(visible))):
            continue
        if lo > match.start():
            left = normalized(text[match.start() : lo])
            if left.endswith(("非", "未", "不", "无")) or (
                owner and visible.startswith(owner) and re.search(r"[一-鿿]$", left)
            ):
                return "incomplete_scope", "归纳请求从字段主体中途开始，无法核实完整主体。"
        # Don't attribute a neighbour's amount to the first subject in a list.
        parts = re.split(r"(?<!\d),|,(?!\d)", visible)
        for i, part in enumerate(parts):
            prefix, field, remainder = part.partition(label)
            if not field:
                continue
            subject = (prefix.strip() or (parts[i - 1].strip() if i else "")).removesuffix("的")
            if not owner or not subject:
                continue
            found = wanted.intersection(relevant(_units(remainder)))
            if subject == owner:
                direct.update(found)
            elif subject == "非" + owner or owner == "非" + subject:
                opposite.update(found)
    if opposite - direct:
        return "wrong_subject", "引用中所述主体与所问主体的否定条件相反。"
    return None


def _restriction(question, label, claim, measures, doc, candidate, span):
    # The original candidate can veto a clipped answer, never supply unseen support.
    source = candidate or doc
    base = doc.get("start", 0) if candidate else 0
    lo, hi = span if span is not None else (0, len(doc["text"]))
    values = {number for number, _ in measures}
    gap = _subject_gap(source["text"], base + lo, base + hi, question, label, measures)
    if gap:
        return gap
    for start, end, kind, a, b in _bound_facts(source["text"]):
        if label not in a or not values.intersection(VALUE.findall(a + b)):
            continue
        if kind == "revision" and label not in b:
            continue
        if end <= base + lo or start >= base + hi:
            continue
        if start < base + lo or end > base + hi:
            return "incomplete_scope", "归纳请求未包含完整的适用条件或版本说明。"
        if kind == "scope":
            if normalized(source["text"][start:end]).rstrip("。!?;") == claim.rstrip("。!?;"):
                continue
            if not _keeps_scope(a, b, claim, label, question):
                return "missing_scope", "结论没有保留原文的适用条件。"
        else:
            old, active = (a, b) if RETIRED.search(a) else (b, a)
            historical = re.search("旧版|废止前|失效前", question)
            expected = old if historical else active
            identified = (
                re.search("旧版|废止前|失效前", claim)
                if historical
                else _current_claim(active, claim, label, question)
            )
            if not identified or (
                not measures.issubset(_units(expected))
                and (
                    historical
                    or not _current_claim(active, claim, label, question, strict_fact=True)
                )
            ):
                return "wrong_revision", "结论的数字与所问版本的生效说明不一致。"
    return None


def recalled_note(doc):
    # User uploads retain their content-addressed URI across bookmark hops.
    return doc.get("origin") == "memory" and doc["url"].startswith("urn:yanji:")


def check_claims(source, topic, evidence, claims, *, visible=None, candidates=()):
    """Use the evidence actually cited, even when a task targets another library."""
    if source != "notes":
        notes = {e["id"] for e in evidence if recalled_note(e)}
        claims = [c for c in claims if notes.intersection(c["refs"])]
        if not claims:
            return None
    return concern(topic, evidence, claims, visible=visible, candidates=candidates)


def concern(topic, evidence, claims, *, visible=None, candidates=()):
    """Find a narrow set of checkable mismatches. Paraphrases may need human review."""
    question = normalized(topic).rstrip("?.。 ")
    issue = conflicts(question, evidence)
    if issue:
        return issue
    # Only literal attribute questions. Open-ended explanations remain a human judgement.
    target = FIELD.search(question) or QUANTIFIED.search(question)
    if not target:
        return None
    key = target.group(1).split("的")[-1]
    if len(key) < 2:
        return None
    # Prefer the full field when present. A short suffix such as 期限 may
    # also occur in the name of another attribute in the same document.
    shown = visible_evidence(evidence, visible)
    label = key if any(key in normalized(d["text"]) for d in evidence) else key[-2:]
    by_ref = {d["id"]: list(clauses(d["text"], key)) for d in shown}
    originals = {d["id"]: d for d in candidates}
    named = []
    other = []
    for claim in claims:
        for part in clauses(claim["text"], key):
            values = set(VALUE.findall(part))
            if values:
                bucket = named if label in part else other
                bucket.append((claim["refs"], values, part, normalized(claim["text"])))

    # An explicit assertion about the target cannot borrow numbers or references
    # from its neighbours. A short answer may omit the field name altogether.
    for refs, values, part, claim in named or other:
        matching = [part for ref in refs for part in by_ref.get(ref, []) if label in part]
        if not matching:
            return {
                "check": "missing_field",
                "reason": "missing",
                "refs": sorted(refs),
                "detail": "引用中没有找到所问字段「" + key + "」的直接依据。",
            }
        supported = {value for part in matching for value in VALUE.findall(part)}
        if re.search("几|多少", question) and not values <= supported:
            parallel = any(
                d["id"] in refs and len(list(clauses(sentence, key))) > 1
                for d in shown
                for sentence in SENTENCES.split(normalized(d["text"]))
                if label in sentence
            )
            detail = (
                f"该条结论的数字和所问字段「{key}」分属不同项目，请核对引用。"
                if parallel
                else f"回答里的数字和所问字段「{key}」没有出现在同一句原文中。"
            )
            return {
                "check": "number_outside_field",
                "reason": "missing",
                "refs": sorted(refs),
                "detail": detail,
            }
        measures = {pair for sentence in matching for pair in _units(sentence)}
        asserted = set(_units(part))
        for value, unit in asserted:
            if unit is None or (
                (value, unit) not in measures
                and any(v == value for v, _ in measures)
                and not any(
                    _same_fact(sentence, claim, label, question)
                    for d in shown
                    if d["id"] in refs
                    for sentence in SENTENCES.split(normalized(d["text"]))
                )
                and not any(
                    _paired_fact(d["text"], claim, label, question)
                    for d in shown
                    if d["id"] in refs
                )
            ):
                return {
                    "check": "unit_mismatch",
                    "reason": "missing",
                    "refs": sorted(refs),
                    "detail": "结论中的数值和单位未能一起对应到所引字段。",
                }
        for doc in evidence:
            ref = doc["id"]
            if ref not in refs:
                continue
            span = visible.get(ref) if visible is not None else None
            gap = _restriction(question, label, claim, asserted, doc, originals.get(ref), span)
            if gap:
                return {"check": gap[0], "reason": "missing", "refs": [ref], "detail": gap[1]}
    return None
