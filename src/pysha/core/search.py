"""Ranked text search — a small, dependency-free BM25 implementation.

Used by the memory store to rank facts and past messages by relevance instead
of raw substring matching, so "what did I say about the project deadline?"
finds "the Q3 launch deadline is Sept 12" even without exact-phrase overlap.
"""

from __future__ import annotations

import math
import re
from collections import Counter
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
