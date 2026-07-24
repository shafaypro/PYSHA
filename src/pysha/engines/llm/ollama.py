"""Ollama local-LLM engine — runs fully on-device (llama3, mistral, qwen, etc.).

Tool calling works with models that support it (llama3.1+, qwen2.5, mistral-nemo…).
Install with: ``pip install 'pysha[llm-ollama]'``
"""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

import structlog

from pysha.core.engine import LLMMessage, LLMResponse, ToolCall

if TYPE_CHECKING:
    from collections.abc import AsyncIterator

    from pysha.core.engine import ToolSpec

logger = structlog.get_logger(__name__)


class OllamaLLMEngine:
    name = "ollama"
    supports_tools = True

    def __init__(
        self,
        model: str = "llama3.1",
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
        logger.info("llm.ollama.ready", model=self._model, host=self._base_url)

    async def stop(self) -> None:
        self._client = None

    @staticmethod
    def _to_ollama(messages: list[LLMMessage]) -> list[dict]:
        out: list[dict] = []
        for m in messages:
            if m.role == "assistant" and m.tool_calls:
                out.append(
                    {
                        "role": "assistant",
                        "content": m.content,
                        "tool_calls": [
                            {"function": {"name": c.name, "arguments": c.arguments}}
                            for c in m.tool_calls
                        ],
                    }
                )
            elif m.role == "tool":
                out.append({"role": "tool", "content": m.content})
            else:
                out.append({"role": m.role, "content": m.content})
        return out

    async def chat(
        self,
        messages: list[LLMMessage],
        *,
        temperature: float = 0.7,
        max_tokens: int = 1024,
    ) -> LLMResponse:
        assert self._client is not None
        resp = await self._client.chat(
            model=self._model,
            messages=self._to_ollama(messages),
            options={"temperature": temperature, "num_predict": max_tokens},
        )
        return LLMResponse(content=resp["message"]["content"], model=self._model)

    async def chat_with_tools(
        self,
        messages: list[LLMMessage],
        *,
        tools: list[ToolSpec],
        temperature: float = 0.7,
        max_tokens: int = 1024,
    ) -> LLMResponse:
        assert self._client is not None
        resp = await self._client.chat(
            model=self._model,
            messages=self._to_ollama(messages),
            options={"temperature": temperature, "num_predict": max_tokens},
            tools=[
                {
                    "type": "function",
                    "function": {
                        "name": t.name,
                        "description": t.description,
                        "parameters": t.input_schema,
                    },
                }
                for t in tools
            ],
        )
        message = resp.get("message", {})
        calls = [
            ToolCall(
                id=f"call_{uuid.uuid4().hex[:8]}",
                name=tc["function"]["name"],
                arguments=dict(tc["function"].get("arguments") or {}),
            )
            for tc in message.get("tool_calls") or []
        ]
        return LLMResponse(
            content=message.get("content", ""),
            model=self._model,
            tool_calls=calls,
        )

    async def stream_chat(
        self,
        messages: list[LLMMessage],
        *,
        temperature: float = 0.7,
        max_tokens: int = 1024,
    ) -> AsyncIterator[str]:
        assert self._client is not None
        stream = await self._client.chat(
            model=self._model,
            messages=self._to_ollama(messages),
            options={"temperature": temperature, "num_predict": max_tokens},
            stream=True,
        )
        async for part in stream:
            text = part.get("message", {}).get("content", "")
            if text:
                yield text
