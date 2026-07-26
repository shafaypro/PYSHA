"""Ranked text search — BM25, cosine similarity, and rank fusion (no deps).

Used by the memory store: BM25 ranks facts/messages lexically; when an
embedding engine is configured, cosine similarity ranks them semantically and
reciprocal-rank fusion merges the two orderings into a hybrid result.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Hashable, Sequence
from typing import TypeVar

_TOKEN_RE = re.compile(r"[a-z0-9]+")

# BM25 constants (standard defaults).
_K1 = 1.5
_B = 0.75

T = TypeVar("T")


def tokenize(text: str) -> list[str]:
    return _TOKEN_RE.findall(text.lower())


def rank(
    query: str,
    documents: list[tuple[T, str]],
    *,
    limit: int = 5,
    min_score: float = 0.0,
) -> list[T]:
    """Rank ``(item, text)`` documents against *query*; return top items.

    Documents with no token overlap score 0 and are dropped. Ties keep the
    input order (newest-first callers therefore prefer newer entries).
    """
    query_tokens = tokenize(query)
    if not query_tokens or not documents:
        return []
    doc_tokens = [tokenize(text) for _, text in documents]
    doc_counts = [Counter(tokens) for tokens in doc_tokens]
    n_docs = len(documents)
    avg_len = sum(len(t) for t in doc_tokens) / n_docs or 1.0

    # document frequency per query term
    df = {
        term: sum(1 for counts in doc_counts if term in counts)
        for term in set(query_tokens)
    }

    scored: list[tuple[float, int]] = []
    for i, counts in enumerate(doc_counts):
        length = len(doc_tokens[i]) or 1
        score = 0.0
        for term in query_tokens:
            tf = counts.get(term, 0)
            if not tf:
                continue
            idf = math.log(1 + (n_docs - df[term] + 0.5) / (df[term] + 0.5))
            score += idf * (tf * (_K1 + 1)) / (tf + _K1 * (1 - _B + _B * length / avg_len))
        if score > min_score:
            scored.append((score, i))
    scored.sort(key=lambda pair: (-pair[0], pair[1]))
    return [documents[i][0] for _, i in scored[:limit]]


def cosine(a: Sequence[float], b: Sequence[float]) -> float:
    """Cosine similarity of two vectors (0.0 when either is zero/mismatched)."""
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    norm_a = math.sqrt(sum(x * x for x in a))
    norm_b = math.sqrt(sum(y * y for y in b))
    if not norm_a or not norm_b:
        return 0.0
    return dot / (norm_a * norm_b)


H = TypeVar("H", bound=Hashable)


def rrf_merge(rankings: Sequence[Sequence[H]], *, limit: int = 5, k: int = 60) -> list[H]:
    """Reciprocal-rank fusion: merge several ranked lists into one.

    Items appearing high in any list score well; items appearing in several
    lists score best. ``k`` dampens the impact of exact rank positions.
    """
    scores: dict[H, float] = {}
    first_seen: dict[H, int] = {}
    order = 0
    for ranking in rankings:
        for position, item in enumerate(ranking):
            scores[item] = scores.get(item, 0.0) + 1.0 / (k + position + 1)
            if item not in first_seen:
                first_seen[item] = order
                order += 1
    merged = sorted(scores, key=lambda item: (-scores[item], first_seen[item]))
    return merged[:limit]
