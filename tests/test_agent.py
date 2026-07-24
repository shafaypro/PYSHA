"""Agent-mode tests — tool-calling loop, schemas, fallback (no network)."""

from __future__ import annotations

from dataclasses import dataclass, field

import pytest

from pysha.core.agent import DEFAULT_INPUT_SCHEMA, AgentRunner, skill_to_tool
from pysha.core.engine import LLMMessage, LLMResponse, ToolCall
from pysha.core.events import EventBus
from pysha.skills.base import SkillContext, SkillResult
from pysha.skills.calculator import CalculatorSkill
from pysha.skills.datetime_skill import DateTimeSkill


@dataclass
class FakeToolLLM:
    """Scripted tool-capable LLM: returns queued responses in order."""

    name: str = "fake-tools"
    supports_tools: bool = True
    script: list[LLMResponse] = field(default_factory=list)
    calls: list[list[LLMMessage]] = field(default_factory=list)

    async def start(self) -> None: ...
    async def stop(self) -> None: ...

    async def chat(self, messages, *, temperature=0.7, max_tokens=1024):
        return LLMResponse(content="plain-chat", model=self.name)

    async def stream_chat(self, messages, *, temperature=0.7, max_tokens=1024):
        yield "plain-chat"

    async def chat_with_tools(self, messages, *, tools, temperature=0.7, max_tokens=1024):
        self.calls.append(list(messages))
        return self.script.pop(0)


def make_ctx_factory(assistant):
    def factory(utterance: str) -> SkillContext:
        return SkillContext(utterance=utterance, memory=assistant.memory, store=assistant.store)

    return factory


@pytest.mark.asyncio
async def test_agent_executes_tool_then_answers(assistant):
    llm = FakeToolLLM(
        script=[
            LLMResponse(
                content="",
                tool_calls=[ToolCall(id="t1", name="calculator", arguments={"expression": "2+3"})],
            ),
            LLMResponse(content="The answer is 5."),
        ]
    )
    runner = AgentRunner(llm, {"calculator": CalculatorSkill()}, EventBus())
    result = await runner.run(
        [LLMMessage(role="user", content="what is 2+3?")], make_ctx_factory(assistant)
    )
    assert result.reply == "The answer is 5."
    assert result.steps[0].tool == "calculator"
    assert "2+3 = 5" in result.steps[0].result
    # Second LLM call must include the assistant tool_use turn + tool result.
    roles = [m.role for m in llm.calls[1]]
    assert roles == ["user", "assistant", "tool"]


@pytest.mark.asyncio
async def test_agent_reports_unknown_tool_as_error(assistant):
    llm = FakeToolLLM(
        script=[
            LLMResponse(
                content="",
                tool_calls=[ToolCall(id="t1", name="nope", arguments={})],
            ),
            LLMResponse(content="done"),
        ]
    )
    runner = AgentRunner(llm, {}, EventBus())
    result = await runner.run(
        [LLMMessage(role="user", content="hi")], make_ctx_factory(assistant)
    )
    assert result.steps[0].is_error
    assert result.reply == "done"


@pytest.mark.asyncio
async def test_agent_stops_at_max_iterations(assistant):
    looping = LLMResponse(
        content="",
        tool_calls=[ToolCall(id="t", name="datetime", arguments={"unit": "time"})],
    )
    llm = FakeToolLLM(script=[looping, looping, looping])
    runner = AgentRunner(llm, {"datetime": DateTimeSkill()}, EventBus(), max_iterations=3)
    result = await runner.run(
        [LLMMessage(role="user", content="loop forever")], make_ctx_factory(assistant)
    )
    assert result.iterations == 3
    # Falls back to the last successful tool output rather than an apology.
    assert "It's" in result.reply


def test_skill_to_tool_uses_declared_schema():
    tool = skill_to_tool(CalculatorSkill())
    assert tool.name == "calculator"
    assert "expression" in tool.input_schema["properties"]


def test_skill_to_tool_defaults_to_query_schema():
    class Bare:
        name = "bare"
        description = "a bare skill"
        triggers: list[str] = []

        async def handle(self, ctx):
            return SkillResult(response="ok")

    assert skill_to_tool(Bare()).input_schema == DEFAULT_INPUT_SCHEMA


@pytest.mark.asyncio
async def test_assistant_uses_agent_when_llm_supports_tools(assistant):
    assistant.llm = FakeToolLLM(script=[LLMResponse(content="agent-reply")])
    assert assistant.agent_enabled
    reply = await assistant.handle_text("hello there")
    assert reply == "agent-reply"


@pytest.mark.asyncio
async def test_assistant_falls_back_to_classic_routing(assistant):
    # Default FakeLLM has no tool support → regex fast-path still works.
    assert not assistant.agent_enabled
    reply = await assistant.handle_text("what's the time?")
    assert "It's" in reply
