"""MCP integration tests — config parsing, provider routing, live stdio server."""

from __future__ import annotations

import importlib.util
from dataclasses import dataclass, field

import pytest

from pysha.core.agent import AgentRunner
from pysha.core.engine import LLMMessage, LLMResponse, ToolCall, ToolSpec
from pysha.core.events import EventBus
from pysha.core.mcp import MCPManager, parse_mcp_config
from pysha.skills.base import SkillContext

HAS_MCP = importlib.util.find_spec("mcp") is not None


# ------------------------------------------------------------------ config

def test_parse_mcp_config_stdio_and_http():
    raw = (
        '[{"name": "fs", "command": "npx", "args": ["-y", "server-fs"]},'
        ' {"name": "remote api!", "url": "https://example.com/mcp"}]'
    )
    configs = parse_mcp_config(raw)
    assert [c.name for c in configs] == ["fs", "remote_api_"]
    assert configs[0].command == "npx" and configs[0].args == ["-y", "server-fs"]
    assert configs[1].url == "https://example.com/mcp"


@pytest.mark.parametrize("raw", ["", "   ", "not-json", '{"name": "x"}', '[{"name": "x"}]'])
def test_parse_mcp_config_rejects_bad_input(raw):
    assert parse_mcp_config(raw) == []


# ------------------------------------------------------------------ provider routing

@dataclass
class FakeProvider:
    calls: list[tuple[str, dict]] = field(default_factory=list)

    def tools(self) -> list[ToolSpec]:
        return [
            ToolSpec(
                name="ext__echo",
                description="Echo back the input.",
                input_schema={
                    "type": "object",
                    "properties": {"text": {"type": "string"}},
                    "required": ["text"],
                },
            )
        ]

    async def call(self, name: str, arguments: dict) -> str:
        self.calls.append((name, arguments))
        return f"echo:{arguments.get('text')}"


@dataclass
class ScriptedLLM:
    name: str = "scripted"
    supports_tools: bool = True
    script: list[LLMResponse] = field(default_factory=list)
    seen_tools: list[list[ToolSpec]] = field(default_factory=list)

    async def start(self) -> None: ...
    async def stop(self) -> None: ...

    async def chat(self, messages, *, temperature=0.7, max_tokens=1024):
        return LLMResponse(content="plain")

    async def stream_chat(self, messages, *, temperature=0.7, max_tokens=1024):
        yield "plain"

    async def chat_with_tools(self, messages, *, tools, temperature=0.7, max_tokens=1024):
        self.seen_tools.append(list(tools))
        return self.script.pop(0)


@pytest.mark.asyncio
async def test_agent_routes_calls_to_provider(assistant):
    provider = FakeProvider()
    llm = ScriptedLLM(
        script=[
            LLMResponse(
                content="",
                tool_calls=[ToolCall(id="c1", name="ext__echo", arguments={"text": "hi"})],
            ),
            LLMResponse(content="The tool said hi."),
        ]
    )
    runner = AgentRunner(llm, {}, EventBus(), providers=[provider])

    def ctx_factory(utterance: str) -> SkillContext:
        return SkillContext(utterance=utterance, memory=assistant.memory, store=assistant.store)

    result = await runner.run([LLMMessage(role="user", content="echo hi")], ctx_factory)
    assert result.reply == "The tool said hi."
    assert provider.calls == [("ext__echo", {"text": "hi"})]
    # Provider tools were offered to the LLM.
    assert any(t.name == "ext__echo" for t in llm.seen_tools[0])


# ------------------------------------------------------------------ live stdio server

SERVER_SCRIPT = """
from mcp.server.fastmcp import FastMCP

mcp = FastMCP("testsrv")

@mcp.tool()
def add(a: int, b: int) -> int:
    \"\"\"Add two integers.\"\"\"
    return a + b

mcp.run()
"""


@pytest.mark.skipif(not HAS_MCP, reason="mcp package not installed")
@pytest.mark.asyncio
async def test_mcp_manager_connects_to_stdio_server(tmp_path):
    import sys

    server_path = tmp_path / "server.py"
    server_path.write_text(SERVER_SCRIPT)
    configs = parse_mcp_config(
        f'[{{"name": "testsrv", "command": "{sys.executable}", "args": ["{server_path}"]}}]'
    )
    manager = MCPManager(configs)
    await manager.start()
    try:
        tools = manager.tools()
        assert any(t.name == "testsrv__add" for t in tools)
        result = await manager.call("testsrv__add", {"a": 2, "b": 40})
        assert "42" in result
    finally:
        await manager.stop()
