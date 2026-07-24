"""OpenAI GPT engine — chat, streaming, and function calling.

Install with: ``pip install 'pysha[llm-openai]'``
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import structlog

from pysha.core.engine import LLMMessage, LLMResponse, ToolCall

if TYPE_CHECKING:
    from collections.abc import AsyncIterator, Awaitable, Callable

    from pysha.core.engine import ToolSpec

logger = structlog.get_logger(__name__)


class OpenAILLMEngine:
    name = "openai"
    supports_tools = True

    def __init__(
        self,
        api_key: str | None = None,
        model: str = "gpt-4o",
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
        logger.info("llm.openai.ready", model=self._model)

    async def stop(self) -> None:
        if self._client is not None:
            await self._client.close()
            self._client = None

    @staticmethod
    def _to_openai(messages: list[LLMMessage]) -> list[dict]:
        out: list[dict] = []
        for m in messages:
            if m.role == "assistant" and m.tool_calls:
                out.append(
                    {
                        "role": "assistant",
                        "content": m.content or None,
                        "tool_calls": [
                            {
                                "id": c.id,
                                "type": "function",
                                "function": {
                                    "name": c.name,
                                    "arguments": json.dumps(c.arguments),
                                },
                            }
                            for c in m.tool_calls
                        ],
                    }
                )
            elif m.role == "tool":
                out.append(
                    {"role": "tool", "tool_call_id": m.tool_call_id, "content": m.content}
                )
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
        resp = await self._client.chat.completions.create(
            model=self._model,
            messages=self._to_openai(messages),
            temperature=temperature,
            max_tokens=max_tokens,
        )
        choice = resp.choices[0]
        return LLMResponse(
            content=choice.message.content or "",
            model=self._model,
            usage={
                "prompt_tokens": resp.usage.prompt_tokens if resp.usage else 0,
                "completion_tokens": resp.usage.completion_tokens if resp.usage else 0,
            },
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
        resp = await self._client.chat.completions.create(
            model=self._model,
            messages=self._to_openai(messages),
            temperature=temperature,
            max_tokens=max_tokens,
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
        choice = resp.choices[0]
        calls: list[ToolCall] = []
        for tc in choice.message.tool_calls or []:
            try:
                args = json.loads(tc.function.arguments or "{}")
            except json.JSONDecodeError:
                args = {}
            calls.append(ToolCall(id=tc.id, name=tc.function.name, arguments=args))
        return LLMResponse(
            content=choice.message.content or "",
            model=self._model,
            usage={
                "prompt_tokens": resp.usage.prompt_tokens if resp.usage else 0,
                "completion_tokens": resp.usage.completion_tokens if resp.usage else 0,
            },
            tool_calls=calls,
            stop_reason=choice.finish_reason or "end_turn",
        )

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
        stream = await self._client.chat.completions.create(
            model=self._model,
            messages=self._to_openai(messages),
            temperature=temperature,
            max_tokens=max_tokens,
            stream=True,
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
        content_parts: list[str] = []
        finish_reason = "end_turn"
        # tool-call fragments accumulate by index: {index: [id, name, args-json]}
        fragments: dict[int, list[str]] = {}
        async for chunk in stream:
            choice = chunk.choices[0] if chunk.choices else None
            if choice is None:
                continue
            if choice.finish_reason:
                finish_reason = choice.finish_reason
            delta = choice.delta
            if delta.content:
                content_parts.append(delta.content)
                await on_delta(delta.content)
            for tc in delta.tool_calls or []:
                frag = fragments.setdefault(tc.index, ["", "", ""])
                if tc.id:
                    frag[0] = tc.id
                if tc.function and tc.function.name:
                    frag[1] = tc.function.name
                if tc.function and tc.function.arguments:
                    frag[2] += tc.function.arguments
        calls: list[ToolCall] = []
        for _, (call_id, name, args_json) in sorted(fragments.items()):
            try:
                args = json.loads(args_json or "{}")
            except json.JSONDecodeError:
                args = {}
            calls.append(ToolCall(id=call_id or f"call_{len(calls)}", name=name, arguments=args))
        return LLMResponse(
            content="".join(content_parts),
            model=self._model,
            tool_calls=calls,
            stop_reason=finish_reason,
        )

    async def stream_chat(
        self,
        messages: list[LLMMessage],
        *,
        temperature: float = 0.7,
        max_tokens: int = 1024,
    ) -> AsyncIterator[str]:
        assert self._client is not None
        stream = await self._client.chat.completions.create(
            model=self._model,
            messages=self._to_openai(messages),
            temperature=temperature,
            max_tokens=max_tokens,
            stream=True,
        )
        async for chunk in stream:
            delta = chunk.choices[0].delta.content
            if delta:
                yield delta
