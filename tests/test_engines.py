"""LLM-engine message-mapper tests (no network) — transcript conversion fidelity."""

from __future__ import annotations

from pysha.core.engine import LLMMessage, ToolCall
from pysha.engines.llm.anthropic import AnthropicLLMEngine
from pysha.engines.llm.ollama import OllamaLLMEngine
from pysha.engines.llm.openai import OpenAILLMEngine

TRANSCRIPT = [
    LLMMessage(role="system", content="be helpful"),
    LLMMessage(role="user", content="weather in Paris and 2+2?"),
    LLMMessage(
        role="assistant",
        content="Let me check.",
        tool_calls=(
            ToolCall(id="c1", name="weather", arguments={"city": "Paris"}),
            ToolCall(id="c2", name="calculator", arguments={"expression": "2+2"}),
        ),
    ),
    LLMMessage(role="tool", content="18°C", tool_call_id="c1"),
    LLMMessage(role="tool", content="2+2 = 4", tool_call_id="c2", is_error=False),
    LLMMessage(role="assistant", content="It's 18°C and 2+2 is 4."),
]


def test_anthropic_split_maps_tools_and_merges_results():
    system, convo = AnthropicLLMEngine._split(TRANSCRIPT)
    assert system == "be helpful"
    assert [m["role"] for m in convo] == ["user", "assistant", "user", "assistant"]
    tool_use = convo[1]["content"]
    assert tool_use[0] == {"type": "text", "text": "Let me check."}
    assert {b["id"] for b in tool_use[1:]} == {"c1", "c2"}
    # Both tool results must merge into ONE user message (Anthropic requirement).
    results = convo[2]["content"]
    assert [b["type"] for b in results] == ["tool_result", "tool_result"]
    assert [b["tool_use_id"] for b in results] == ["c1", "c2"]


def test_anthropic_sampling_gate():
    modern = AnthropicLLMEngine(model="claude-opus-4-8")
    legacy = AnthropicLLMEngine(model="claude-sonnet-4-20250514")
    assert modern._sampling_kwargs(0.7) == {}
    assert legacy._sampling_kwargs(0.7) == {"temperature": 0.7}


def test_openai_mapper_round_trips_tool_calls():
    out = OpenAILLMEngine._to_openai(TRANSCRIPT)
    assert [m["role"] for m in out] == [
        "system", "user", "assistant", "tool", "tool", "assistant",
    ]
    calls = out[2]["tool_calls"]
    assert calls[0]["id"] == "c1" and calls[0]["function"]["name"] == "weather"
    assert '"city": "Paris"' in calls[0]["function"]["arguments"]
    assert out[3] == {"role": "tool", "tool_call_id": "c1", "content": "18°C"}


def test_ollama_mapper_shapes_tool_messages():
    out = OllamaLLMEngine._to_ollama(TRANSCRIPT)
    assert out[2]["tool_calls"][0]["function"] == {
        "name": "weather",
        "arguments": {"city": "Paris"},
    }
    assert out[3] == {"role": "tool", "content": "18°C"}
