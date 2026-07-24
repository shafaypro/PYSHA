"""Anthropic Claude engine — chat, streaming, and native tool use.

Install with: ``pip install 'pysha[llm-anthropic]'``
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import structlog

from pysha.core.engine import LLMMessage, LLMResponse, ToolCall

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Awaitable, Callable

    from pysha.core.engine import ToolSpec

logger = structlog.get_logger(__name__)

# Models that reject sampling parameters (temperature/top_p/top_k) entirely.
_NO_SAMPLING_PREFIXES = ("claude-opus-4-7", "claude-opus-4-8", "claude-sonnet-5", "claude-fable")


class AnthropicLLMEngine:
    """Claude via the official Anthropic Python SDK."""

    name = "anthropic"
    supports_tools = True

    def __init__(
        self,
        api_key: str | None = None,
        model: str = "claude-opus-4-8",
        **_: object,
    ) -> None:
        self._api_key = api_key
        self._model = model
        self._client = None

    async def start(self) -> None:
        try:
            from anthropic import AsyncAnthropic  # type: ignore[import-not-found]
        except ImportError as exc:
            raise RuntimeError(
                "Install the LLM extra:  pip install 'pysha[llm-anthropic]'"
            ) from exc
        self._client = AsyncAnthropic(api_key=self._api_key)
        logger.info("llm.anthropic.ready", model=self._model)

    async def stop(self) -> None:
        if self._client is not None:
            await self._client.close()
            self._client = None

    # ------------------------------------------------------------------ mapping

    @staticmethod
    def _split(messages: list[LLMMessage]) -> tuple[str, list[dict]]:
        """Convert engine-neutral messages into (system, anthropic-messages)."""
        system_chunks = [m.content for m in messages if m.role == "system"]
        convo: list[dict] = []
        for m in messages:
            if m.role == "system":
                continue
            if m.role == "assistant" and m.tool_calls:
                blocks: list[dict] = []
                if m.content:
                    blocks.append({"type": "text", "text": m.content})
                blocks.extend(
                    {"type": "tool_use", "id": c.id, "name": c.name, "input": c.arguments}
                    for c in m.tool_calls
                )
                convo.append({"role": "assistant", "content": blocks})
            elif m.role == "tool":
                block = {
                    "type": "tool_result",
                    "tool_use_id": m.tool_call_id,
                    "content": m.content,
                    "is_error": m.is_error,
                }
                # All tool_results for one assistant turn must share a single
                # user message — merge consecutive tool messages.
                if convo and convo[-1]["role"] == "user" and isinstance(convo[-1]["content"], list):
                    convo[-1]["content"].append(block)
                else:
                    convo.append({"role": "user", "content": [block]})
            elif m.role in {"user", "assistant"}:
                convo.append({"role": m.role, "content": m.content})
        return "\n\n".join(system_chunks), convo

    def _sampling_kwargs(self, temperature: float) -> dict[str, Any]:
        """Sampling params are rejected on Opus 4.7+/Sonnet 5/Fable — omit them there."""
        if self._model.startswith(_NO_SAMPLING_PREFIXES):
            return {}
        return {"temperature": temperature}

    # ------------------------------------------------------------------ API

    async def chat(
        self,
        messages: list[LLMMessage],
        *,
        temperature: float = 0.7,
        max_tokens: int = 1024,
    ) -> LLMResponse:
        assert self._client is not None
        system, convo = self._split(messages)
        resp = await self._client.messages.create(
            model=self._model,
            system=system or "You are a helpful assistant.",
            messages=convo,
            max_tokens=max_tokens,
            **self._sampling_kwargs(temperature),
        )
        text = "".join(block.text for block in resp.content if block.type == "text")
        return LLMResponse(
            content=text,
            model=self._model,
            usage={
                "input_tokens": resp.usage.input_tokens,
                "output_tokens": resp.usage.output_tokens,
            },
            stop_reason=resp.stop_reason or "end_turn",
        )

    async def chat_with_tools(
        self,
        messages: list[LLMMessage],
        *,
        tools: list[ToolSpec],
        temperature: float = 0.7,
        max_tokens: int = 1024,
    ) -> LLMResponse:
        assert self._client is not None
        system, convo = self._split(messages)
        resp = await self._client.messages.create(
            model=self._model,
            system=system or "You are a helpful assistant.",
            messages=convo,
            max_tokens=max_tokens,
            tools=[
                {"name": t.name, "description": t.description, "input_schema": t.input_schema}
                for t in tools
            ],
            **self._sampling_kwargs(temperature),
        )
        text = "".join(block.text for block in resp.content if block.type == "text")
        calls = [
            ToolCall(id=block.id, name=block.name, arguments=dict(block.input))
            for block in resp.content
            if block.type == "tool_use"
        ]
        return LLMResponse(
            content=text,
            model=self._model,
            usage={
                "input_tokens": resp.usage.input_tokens,
                "output_tokens": resp.usage.output_tokens,
            },
            tool_calls=calls,
            stop_reason=resp.stop_reason or "end_turn",
        )

    async def stream_chat(
        self,
        messages: list[LLMMessage],
        *,
        temperature: float = 0.7,
        max_tokens: int = 1024,
    ) -> AsyncIterator[str]:
        assert self._client is not None
        system, convo = self._split(messages)
        async with self._client.messages.stream(
            model=self._model,
            system=system or "You are a helpful assistant.",
            messages=convo,
            max_tokens=max_tokens,
            **self._sampling_kwargs(temperature),
        ) as stream:
            async for text in stream.text_stream:
                yield text

    async def stream_chat_with_tools(
        self,
        messages: list[LLMMessage],
        *,
        tools: list[ToolSpec],
        on_delta: Callable[[str], Awaitable[None]],
        temperature: float = 0.7,
        max_tokens: int = 1024,
    ) -> LLMResponse:
        """Like :meth:`chat_with_tools`, streaming text deltas to *on_delta*."""
        assert self._client is not None
        system, convo = self._split(messages)
        async with self._client.messages.stream(
            model=self._model,
            system=system or "You are a helpful assistant.",
            messages=convo,
            max_tokens=max_tokens,
            tools=[
                {"name": t.name, "description": t.description, "input_schema": t.input_schema}
                for t in tools
            ],
            **self._sampling_kwargs(temperature),
        ) as stream:
            async for text in stream.text_stream:
                await on_delta(text)
            resp = await stream.get_final_message()
        text = "".join(block.text for block in resp.content if block.type == "text")
        calls = [
            ToolCall(id=block.id, name=block.name, arguments=dict(block.input))
            for block in resp.content
            if block.type == "tool_use"
        ]
        return LLMResponse(
            content=text,
            model=self._model,
            usage={
                "input_tokens": resp.usage.input_tokens,
                "output_tokens": resp.usage.output_tokens,
            },
            tool_calls=calls,
            stop_reason=resp.stop_reason or "end_turn",
        )
