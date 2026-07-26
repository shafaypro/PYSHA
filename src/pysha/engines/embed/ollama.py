"""Ollama local embedding engine (nomic-embed-text by default).

Install with: ``pip install 'pysha[llm-ollama]'`` and pull the model:
``ollama pull nomic-embed-text``.
"""

from __future__ import annotations

import structlog

logger = structlog.get_logger(__name__)


class OllamaEmbeddingEngine:
    name = "ollama"

    def __init__(
        self,
        model: str = "nomic-embed-text",
        base_url: str = "http://localhost:11434",
        **_: object,
    ) -> None:
        self._model = model
        self._base_url = base_url
        self._client = None

    async def start(self) -> None:
        try:
            from ollama import AsyncClient  # type: ignore[import-not-found]
        except ImportError as exc:
            raise RuntimeError(
                "Install the LLM extra:  pip install 'pysha[llm-ollama]'"
            ) from exc
        self._client = AsyncClient(host=self._base_url)
        logger.info("embed.ollama.ready", model=self._model, host=self._base_url)

    async def stop(self) -> None:
        self._client = None

    async def embed(self, texts: list[str]) -> list[list[float]]:
        assert self._client is not None
        resp = await self._client.embed(model=self._model, input=texts)
        return [list(vec) for vec in resp["embeddings"]]
