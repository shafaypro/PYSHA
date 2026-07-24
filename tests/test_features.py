"""Tests for v2.3 features: digest, profile, sessions, reminders, units,
streaming deltas, tool timeouts, and parallel tool execution."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

import pytest

from pysha.core.agent import AgentRunner
from pysha.core.engine import LLMMessage, LLMResponse, ToolCall
from pysha.core.events import EventBus
from pysha.core.memory import ConversationMemory
from pysha.skills.base import SkillContext, SkillResult
from pysha.skills.reminders import RemindersSkill
from pysha.skills.unit_convert import convert

# ------------------------------------------------------------------ memory


def test_digest_absorbs_evicted_turns():
    mem = ConversationMemory(capacity=2)
    mem.add("user", "first message")
    mem.add("assistant", "first reply")
    mem.add("user", "second message")  # evicts "first message"
    assert "user: first message" in mem.digest
    condensed = [m for m in mem.to_llm_messages() if "condensed" in m.content]
    assert condensed and "first message" in condensed[0].content


def test_memory_load_replaces_state():
    mem = ConversationMemory(capacity=3)
    mem.add("user", "old")
    mem.load([("user", "a"), ("assistant", "b")])
    assert [e.content for e in mem.recent()] == ["a", "b"]


@pytest.mark.asyncio
async def test_fact_search_and_profile(assistant):
    await assistant.store.set_fact("profile:name", "Shafay")
    await assistant.store.set_fact("wifi password", "hunter2")
    assert await assistant.store.search_facts("wifi") == {"wifi password": "hunter2"}
    assert await assistant.store.list_facts("profile:") == {"profile:name": "Shafay"}
    prompt = await assistant._agent_prompt()
    assert "name: Shafay" in prompt


# ------------------------------------------------------------------ sessions


@pytest.mark.asyncio
async def test_session_lifecycle(assistant):
    first = assistant.session_id
    await assistant.store.ensure_session(first)
    await assistant.handle_text("hello title source")
    sessions = await assistant.store.list_sessions()
    assert any(s["id"] == first and s["title"].startswith("hello title") for s in sessions)

    second = await assistant.new_session()
    assert second != first and len(assistant.memory) == 0

    await assistant.switch_session(first)
    assert assistant.session_id == first
    assert any("hello title source" in e.content for e in assistant.memory.recent())

    await assistant.store.delete_session(first)
    remaining = {s["id"] for s in await assistant.store.list_sessions()}
    assert first not in remaining


# ------------------------------------------------------------------ reminders


@pytest.mark.asyncio
async def test_reminder_set_due_resolve(assistant):
    ctx = SkillContext(
        utterance="", memory=assistant.memory, store=assistant.store,
        extras={"session_id": assistant.session_id},
    )
    result = await RemindersSkill().run_tool(
        {"action": "set", "text": "stretch", "in_minutes": 0.001}, ctx
    )
    assert "stretch" in result.response
    due = await assistant.store.due_reminders(datetime.now(UTC) + timedelta(minutes=1))
    assert [r["text"] for r in due] == ["stretch"]
    assert await assistant.store.resolve_reminder(due[0]["id"])
    assert not await assistant.store.resolve_reminder(due[0]["id"])  # already resolved


@pytest.mark.asyncio
async def test_reminder_classic_trigger(assistant):
    reply = await assistant.handle_text("remind me to hydrate in 5 minutes")
    assert "hydrate" in reply
    assert (await assistant.store.pending_reminders())[0]["text"] == "hydrate"


# ------------------------------------------------------------------ units


def test_unit_conversions():
    assert convert(5, "km", "miles") == pytest.approx(3.10686, rel=1e-4)
    assert convert(212, "f", "c") == pytest.approx(100.0)
    assert convert(1, "gib", "mb") == pytest.approx(1073.741824)
    with pytest.raises(ValueError):
        convert(1, "kg", "miles")
    with pytest.raises(ValueError):
        convert(1, "parsec", "km")


@pytest.mark.asyncio
async def test_unit_convert_classic_path(assistant):
    reply = await assistant.handle_text("convert 10 kg to lbs")
    assert "22.0462" in reply


# ------------------------------------------------------------------ agent loop

def make_ctx_factory(assistant):
    def factory(utterance: str) -> SkillContext:
        return SkillContext(utterance=utterance, memory=assistant.memory, store=assistant.store)

    return factory


@dataclass
class StreamingToolLLM:
    """Tool-capable LLM that streams its text via stream_chat_with_tools."""

    name: str = "streaming"
    supports_tools: bool = True
    script: list[LLMResponse] = field(default_factory=list)

    async def start(self) -> None: ...
    async def stop(self) -> None: ...

    async def chat(self, messages, *, temperature=0.7, max_tokens=1024):
        return LLMResponse(content="plain")

    async def stream_chat(self, messages, *, temperature=0.7, max_tokens=1024):
        yield "plain"

    async def chat_with_tools(self, messages, *, tools, temperature=0.7, max_tokens=1024):
        raise AssertionError("streaming path should be used")

    async def stream_chat_with_tools(
        self, messages, *, tools, on_delta, temperature=0.7, max_tokens=1024
    ):
        response = self.script.pop(0)
        for chunk in response.content.split(" "):
            await on_delta(chunk + " ")
        return response


@pytest.mark.asyncio
async def test_agent_streams_deltas(assistant):
    llm = StreamingToolLLM(script=[LLMResponse(content="streamed final reply")])
    events = EventBus()
    deltas: list[str] = []

    async def collect(event):
        deltas.append(event.data["text"])

    events.on("agent.delta", collect)
    runner = AgentRunner(llm, {}, events)
    result = await runner.run(
        [LLMMessage(role="user", content="hi")], make_ctx_factory(assistant)
    )
    assert result.reply == "streamed final reply"
    assert "".join(deltas).strip() == "streamed final reply"


@dataclass
class SlowSkill:
    name: str = "slow"
    description: str = "sleeps"
    triggers: list = field(default_factory=list)
    started: int = 0

    async def handle(self, ctx: SkillContext) -> SkillResult:
        self.started += 1
        await asyncio.sleep(5)
        return SkillResult(response="done")


@dataclass
class PlainToolLLM:
    name: str = "plain-tools"
    supports_tools: bool = True
    script: list[LLMResponse] = field(default_factory=list)

    async def start(self) -> None: ...
    async def stop(self) -> None: ...

    async def chat(self, messages, *, temperature=0.7, max_tokens=1024):
        return LLMResponse(content="plain")

    async def stream_chat(self, messages, *, temperature=0.7, max_tokens=1024):
        yield "plain"

    async def chat_with_tools(self, messages, *, tools, temperature=0.7, max_tokens=1024):
        return self.script.pop(0)


@pytest.mark.asyncio
async def test_tool_timeout_produces_error_result(assistant):
    llm = PlainToolLLM(
        script=[
            LLMResponse(content="", tool_calls=[ToolCall(id="t", name="slow", arguments={})]),
            LLMResponse(content="recovered"),
        ]
    )
    runner = AgentRunner(llm, {"slow": SlowSkill()}, EventBus(), tool_timeout=0.05, stream=False)
    result = await runner.run(
        [LLMMessage(role="user", content="go")], make_ctx_factory(assistant)
    )
    assert result.steps[0].is_error and "timed out" in result.steps[0].result
    assert result.reply == "recovered"


@pytest.mark.asyncio
async def test_parallel_tool_execution(assistant):
    gate: asyncio.Event = asyncio.Event()
    concurrent = {"peak": 0, "now": 0}

    @dataclass
    class Meet:
        name: str = "meet"
        description: str = "meets"
        triggers: list = field(default_factory=list)
        input_schema: dict = field(default_factory=lambda: {"type": "object", "properties": {}})

        async def run_tool(self, arguments, ctx) -> SkillResult:
            concurrent["now"] += 1
            concurrent["peak"] = max(concurrent["peak"], concurrent["now"])
            if concurrent["now"] == 2:
                gate.set()
            # Both calls must be in-flight together to pass this gate quickly.
            await asyncio.wait_for(gate.wait(), timeout=1)
            concurrent["now"] -= 1
            return SkillResult(response="met")

    llm = PlainToolLLM(
        script=[
            LLMResponse(
                content="",
                tool_calls=[
                    ToolCall(id="a", name="meet", arguments={}),
                    ToolCall(id="b", name="meet", arguments={}),
                ],
            ),
            LLMResponse(content="both done"),
        ]
    )
    runner = AgentRunner(llm, {"meet": Meet()}, EventBus(), stream=False)
    result = await runner.run(
        [LLMMessage(role="user", content="go")], make_ctx_factory(assistant)
    )
    assert result.reply == "both done"
    assert concurrent["peak"] == 2
