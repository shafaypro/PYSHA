"""OpenAI embedding engine (text-embedding-3-small by default).

Install with: ``pip install 'pysha[llm-openai]'``
"""

from __future__ import annotations

import structlog

logger = structlog.get_logger(__name__)


class OpenAIEmbeddingEngine:
    name = "openai"

    def __init__(
        self,
        api_key: str | None = None,
        model: str = "text-embedding-3-small",
        **_: object,
    ) -> None:
        self._api_key = api_key
        self._model = model
        self._client = None

    async def start(self) -> None:
        try:
            from openai import AsyncOpenAI  # type: ignore[import-not-found]
        except ImportError as exc:
            raise RuntimeError(
                "Install the LLM extra:  pip install 'pysha[llm-openai]'"
            ) from exc
        self._client = AsyncOpenAI(api_key=self._api_key)
        logger.info("embed.openai.ready", model=self._model)

    async def stop(self) -> None:
        if self._client is not None:
            await self._client.close()
            self._client = None

    async def embed(self, texts: list[str]) -> list[list[float]]:
        assert self._client is not None
        resp = await self._client.embeddings.create(model=self._model, input=texts)
        by_index = sorted(resp.data, key=lambda item: item.index)
        return [item.embedding for item in by_index]
