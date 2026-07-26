"""Semantic-memory tests — fake embedder, hybrid search, CLI ask, export."""

from __future__ import annotations

from dataclasses import dataclass

import pytest

from pysha.core.search import cosine, rrf_merge

# Toy embedding space: synonyms share a dimension, unrelated words don't.
_VECTORS = {
    "car": [1.0, 0.1, 0.0],
    "automobile": [0.95, 0.15, 0.0],
    "tesla": [0.9, 0.2, 0.1],
    "banana": [0.0, 0.0, 1.0],
    "fruit": [0.0, 0.1, 0.9],
}


@dataclass
class FakeEmbedder:
    name: str = "fake-embed"

    async def start(self) -> None: ...
    async def stop(self) -> None: ...

    async def embed(self, texts: list[str]) -> list[list[float]]:
        out: list[list[float]] = []
        for text in texts:
            vec = [0.0, 0.0, 0.0]
            for word, wv in _VECTORS.items():
                if word in text.lower():
                    vec = [a + b for a, b in zip(vec, wv, strict=True)]
            out.append(vec)
        return out


# ------------------------------------------------------------------ primitives


def test_cosine_similarity_basics():
    assert cosine([1, 0], [1, 0]) == pytest.approx(1.0)
    assert cosine([1, 0], [0, 1]) == pytest.approx(0.0)
    assert cosine([], [1.0]) == 0.0
    assert cosine([1, 0], [1, 0, 0]) == 0.0  # dimension mismatch


def test_rrf_merge_rewards_agreement():
    merged = rrf_merge([["a", "b", "c"], ["b", "d"]], limit=3)
    assert merged[0] == "b"  # appears in both lists
    assert set(merged) <= {"a", "b", "c", "d"}
    assert rrf_merge([], limit=3) == []


# ------------------------------------------------------------------ hybrid search


@pytest.mark.asyncio
async def test_semantic_search_finds_synonyms(assistant):
    assistant.store.attach_embedder(FakeEmbedder())
    await assistant.store.set_fact("my car", "my car is a red tesla")
    await assistant.store.set_fact("snack", "bananas are my favourite fruit")
    # "automobile" shares no token with the fact — BM25 alone would miss it.
    found = await assistant.store.search_facts("automobile")
    assert "my car" in found
    assert "snack" not in found


@pytest.mark.asyncio
async def test_forgetting_removes_embedding(assistant):
    assistant.store.attach_embedder(FakeEmbedder())
    await assistant.store.set_fact("my car", "a tesla")
    await assistant.store.set_fact("my car", "")  # forget
    assert await assistant.store.search_facts("automobile") == {}


@pytest.mark.asyncio
async def test_search_still_works_without_embedder(assistant):
    assistant.store.attach_embedder(None)
    await assistant.store.set_fact("wifi", "password hunter2")
    assert "wifi" in await assistant.store.search_facts("wifi password")


# ------------------------------------------------------------------ CLI ask


def test_cli_ask_one_shot(tmp_path, monkeypatch):
    from click.testing import CliRunner

    from pysha.__main__ import cli

    monkeypatch.setenv("PYSHA_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("PYSHA_LLM_ENGINE", "none")
    monkeypatch.setenv("PYSHA_STT_ENGINE", "none")
    monkeypatch.setenv("PYSHA_TTS_ENGINE", "none")
    result = CliRunner().invoke(cli, ["ask", "what time is it?"])
    assert result.exit_code == 0
    assert "It's" in result.output

    result = CliRunner().invoke(cli, ["ask", "--json", "convert 5 km to miles"])
    assert result.exit_code == 0
    assert '"reply"' in result.output and "3.10686" in result.output
