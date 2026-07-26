"""Ranked-search (BM25) tests."""

from __future__ import annotations

import pytest

from pysha.core.search import rank, tokenize


def test_tokenize_lowercases_and_splits():
    assert tokenize("The Q3-Launch deadline: Sept 12!") == [
        "the", "q3", "launch", "deadline", "sept", "12",
    ]


def test_rank_orders_by_relevance():
    docs = [
        ("groceries", "buy milk and eggs at the store"),
        ("deadline", "the q3 launch deadline is september 12"),
        ("launch-notes", "launch checklist: deadline reviews and launch comms"),
    ]
    result = rank("launch deadline", docs, limit=3)
    # Both matching docs returned, irrelevant one dropped.
    assert set(result) == {"deadline", "launch-notes"}
    assert "groceries" not in result


def test_rank_drops_no_overlap_and_handles_empty():
    docs = [("a", "alpha beta"), ("b", "gamma delta")]
    assert rank("omega", docs) == []
    assert rank("", docs) == []
    assert rank("alpha", []) == []


def test_rank_prefers_earlier_on_ties():
    docs = [("new", "meeting notes"), ("old", "meeting notes")]
    assert rank("meeting", docs, limit=1) == ["new"]


@pytest.mark.asyncio
async def test_store_search_is_ranked_not_substring(assistant):
    await assistant.store.set_fact("deadline", "the q3 launch deadline is september 12")
    await assistant.store.set_fact("groceries", "buy milk and eggs")
    # No exact phrase "project deadline" anywhere — BM25 still finds the fact.
    found = await assistant.store.search_facts("project deadline")
    assert "deadline" in found and "groceries" not in found


@pytest.mark.asyncio
async def test_store_message_search_ranked(assistant):
    await assistant.store.save_message("s1", "user", "let's plan the birthday party")
    await assistant.store.save_message("s1", "assistant", "party planning noted")
    await assistant.store.save_message("s1", "user", "unrelated chatter about weather")
    hits = await assistant.store.search_messages("birthday party plans")
    assert hits and hits[0]["content"] == "let's plan the birthday party"
    assert all("weather" not in h["content"] for h in hits)
