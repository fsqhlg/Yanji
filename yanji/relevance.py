"""A review cue for short passages. Low term overlap must never stop an agent by itself."""

import re

from .retrieval import terms


def sentences(text):
    return [part.strip() for part in re.split(r"(?<=[。！？!?])", text) if part.strip()]


def overlap(question, text):
    """Most query terms seen in a single sentence, along with the query vocabulary size."""
    vocabulary = set(terms(question))
    hits = (len(vocabulary.intersection(terms(s))) for s in sentences(text))
    return max(hits, default=0), len(vocabulary)


def weak_match(question, text):
    matched, total = overlap(question, text)
    # Fixed on the exploratory topics. At equality do not flag the passage.
    if total and 9 * matched < 2 * total:
        return {"matched": matched, "terms": total}
    return None
