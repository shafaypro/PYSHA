"""Agentic tool-use loop — lets the LLM plan and call skills as tools.

Instead of the regex fast-path picking a single skill, the agent runner hands
the LLM a tool catalogue built from every discovered skill and loops:

    LLM → tool_calls → execute skills → tool_results → LLM → … → final answer

Every step is published on the :class:`~pysha.core.events.EventBus` so UIs can
render live activity (``agent.step``, ``agent.tool_call``, ``agent.tool_result``,
``agent.done``).  Works with any engine that satisfies
:class:`~pysha.core.engine.ToolCapableLLMEngine`; the assistant falls back to
classic regex routing otherwise.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Protocol, cast, runtime_checkable

import structlog

from pysha.core.engine import LLMMessage, ToolSpec
from pysha.core.events import Event

if TYPE_CHECKING:
    from collections.abc import Callable

    from pysha.core.events import EventBus
    from pysha.skills.base import Skill, SkillContext, SkillResult

logger = structlog.get_logger(__name__)

#: Schema used for skills that don't declare their own ``input_schema``.
DEFAULT_INPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "query": {
            "type": "string",
            "description": "The user's request, phrased as a natural-language query.",
        }
    },
    "required": ["query"],
}


def skill_to_tool(skill: Skill) -> ToolSpec:
    """Build a :class:`ToolSpec` from a skill (uses ``input_schema`` if declared)."""
    schema = getattr(skill, "input_schema", None) or DEFAULT_INPUT_SCHEMA
    return ToolSpec(name=skill.name, description=skill.description, input_schema=schema)


@runtime_checkable
class ToolProvider(Protocol):
    """A source of extra tools beyond skills (e.g. MCP servers).

    ``tools()`` lists the provider's tool specs; ``call()`` executes one and
    returns its text output (raising on failure).
    """

    def tools(self) -> list[ToolSpec]: ...

    async def call(self, name: str, arguments: dict[str, Any]) -> str: ...


@dataclass(slots=True)
class AgentStep:
    """One executed tool call, kept for tracing/telemetry."""

    tool: str
    arguments: dict[str, Any]
    result: str
    is_error: bool = False


@dataclass(slots=True)
class AgentResult:
    """Outcome of a full agent run."""

    reply: str
    steps: list[AgentStep] = field(default_factory=list)
    iterations: int = 0


class AgentRunner:
    """Drives the tool-use loop between a tool-capable LLM and the skill set."""

    def __init__(
        self,
        llm: Any,
        skills: dict[str, Skill],
        events: EventBus,
        *,
        providers: list[ToolProvider] | None = None,
        max_iterations: int = 8,
        max_tokens: int = 1024,
        tool_timeout: float = 30.0,
        stream: bool = True,
    ) -> None:
        self._llm = llm
        self._skills = skills
        self._events = events
        self._providers = providers or []
        self._max_iterations = max_iterations
        self._max_tokens = max_tokens
        self._tool_timeout = tool_timeout
        self._stream = stream

    @staticmethod
    def supports(llm: Any) -> bool:
        """True if *llm* can drive the agent loop."""
        return bool(getattr(llm, "supports_tools", False)) and hasattr(llm, "chat_with_tools")

    async def run(
        self,
        messages: list[LLMMessage],
        ctx_factory: Callable[[str], SkillContext],
    ) -> AgentResult:
        """Run the loop starting from *messages* (system + conversation so far).

        *ctx_factory* builds a :class:`SkillContext` for a given utterance so
        skills keep access to memory and the persistent store.
        """
        tools = [skill_to_tool(s) for s in self._skills.values()]
        provider_routes: dict[str, ToolProvider] = {}
        for provider in self._providers:
            for spec in provider.tools():
                if spec.name not in self._skills and spec.name not in provider_routes:
                    tools.append(spec)
                    provider_routes[spec.name] = provider
        convo = list(messages)
        steps: list[AgentStep] = []

        for iteration in range(1, self._max_iterations + 1):
            await self._events.emit(Event("agent.step", {"iteration": iteration}))
            response = await self._chat(convo, tools)

            if not response.tool_calls:
                reply = response.content.strip()
                await self._events.emit(Event("agent.done", {"iterations": iteration}))
                return AgentResult(reply=reply, steps=steps, iterations=iteration)

            convo.append(
                LLMMessage(
                    role="assistant",
                    content=response.content,
                    tool_calls=tuple(response.tool_calls),
                )
            )
            for call in response.tool_calls:
                await self._events.emit(
                    Event("agent.tool_call", {"name": call.name, "arguments": call.arguments})
                )
            # Independent calls within one turn execute concurrently.
            results = await asyncio.gather(
                *(
                    self._execute(call.name, call.arguments, ctx_factory, provider_routes)
                    for call in response.tool_calls
                )
            )
            for call, (result_text, is_error) in zip(response.tool_calls, results, strict=True):
                steps.append(
                    AgentStep(
                        tool=call.name,
                        arguments=call.arguments,
                        result=result_text,
                        is_error=is_error,
                    )
                )
                await self._events.emit(
                    Event(
                        "agent.tool_result",
                        {"name": call.name, "result": result_text, "is_error": is_error},
                    )
                )
                convo.append(
                    LLMMessage(
                        role="tool",
                        content=result_text,
                        tool_call_id=call.id,
                        is_error=is_error,
                    )
                )

        logger.warning("agent.max_iterations_reached", limit=self._max_iterations)
        await self._events.emit(Event("agent.done", {"iterations": self._max_iterations}))
        reply = (
            "I gathered some information but couldn't finish reasoning about it. "
            "Could you rephrase or narrow the request?"
        )
        # Prefer the last successful tool output over a bare apology.
        for step in reversed(steps):
            if not step.is_error:
                reply = step.result
                break
        return AgentResult(reply=reply, steps=steps, iterations=self._max_iterations)

    # ------------------------------------------------------------------ LLM

    async def _chat(self, convo: list[LLMMessage], tools: list[ToolSpec]) -> Any:
        """One LLM turn — streamed (emitting ``agent.delta`` events) when supported."""
        stream_fn = getattr(self._llm, "stream_chat_with_tools", None)
        if self._stream and stream_fn is not None:

            async def on_delta(text: str) -> None:
                await self._events.emit(Event("agent.delta", {"text": text}))

            return await stream_fn(convo, tools=tools, on_delta=on_delta,
                                   max_tokens=self._max_tokens)
        return await self._llm.chat_with_tools(convo, tools=tools, max_tokens=self._max_tokens)

    # ------------------------------------------------------------------ tools

    async def _execute(
        self,
        name: str,
        arguments: dict[str, Any],
        ctx_factory: Callable[[str], SkillContext],
        provider_routes: dict[str, ToolProvider],
    ) -> tuple[str, bool]:
        skill = self._skills.get(name)
        if skill is None and name not in provider_routes:
            return f"Unknown tool '{name}'.", True
        try:
            async with asyncio.timeout(self._tool_timeout):
                if skill is not None:
                    result = await self._invoke(skill, arguments, ctx_factory)
                    return result.response or "(no output)", False
                return await provider_routes[name].call(name, arguments), False
        except TimeoutError:
            logger.warning("agent.tool_timeout", tool=name, timeout=self._tool_timeout)
            return f"Tool '{name}' timed out after {self._tool_timeout:g}s.", True
        except Exception as exc:
            logger.warning("agent.tool_failed", tool=name, exc_info=True)
            return f"Tool '{name}' failed: {exc}", True

    @staticmethod
    async def _invoke(
        skill: Skill,
        arguments: dict[str, Any],
        ctx_factory: Callable[[str], SkillContext],
    ) -> SkillResult:
        utterance = str(arguments.get("query", "")) if isinstance(arguments, dict) else ""
        ctx = ctx_factory(utterance)
        ctx.extras["arguments"] = arguments
        run_tool = getattr(skill, "run_tool", None)
        if run_tool is not None:
            return cast("SkillResult", await run_tool(arguments, ctx))
        return await skill.handle(ctx)
