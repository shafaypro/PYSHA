"""Expose PYSHA's skills as an MCP (Model Context Protocol) server.

Run with ``pysha serve-mcp`` (stdio transport). Any MCP-capable client —
Claude Desktop, IDE agents, another PYSHA — can then call PYSHA's skills:

    {"mcpServers": {"pysha": {"command": "pysha", "args": ["serve-mcp"]}}}

Only skills are exposed (no LLM engines are started); persistent memory is
shared with the interactive assistant, so notes saved here appear there too.
Requires: ``pip install 'pysha[mcp]'``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

import structlog

from pysha.core.agent import DEFAULT_INPUT_SCHEMA
from pysha.core.memory import ConversationMemory, MemoryStore
from pysha.core.plugin import PluginLoader
from pysha.skills.base import SkillContext

if TYPE_CHECKING:
    from pysha.config import Settings
    from pysha.skills.base import Skill

logger = structlog.get_logger(__name__)


async def serve_stdio(settings: Settings) -> None:
    """Run the MCP server over stdio until the client disconnects."""
    try:
        import mcp.types as types  # type: ignore
        from mcp.server import Server  # type: ignore
        from mcp.server.stdio import stdio_server  # type: ignore
    except ImportError as exc:  # pragma: no cover
        raise RuntimeError("Install the MCP extra:  pip install 'pysha[mcp]'") from exc

    skills: dict[str, Skill] = PluginLoader.load_all("pysha.skills")
    store = MemoryStore(settings.db_path)
    await store.open()
    memory = ConversationMemory()
    server = Server(settings.assistant_name.lower())

    @server.list_tools()
    async def list_tools() -> list[Any]:
        return [
            types.Tool(
                name=skill.name,
                description=skill.description,
                inputSchema=getattr(skill, "input_schema", None) or DEFAULT_INPUT_SCHEMA,
            )
            for skill in skills.values()
        ]

    @server.call_tool()
    async def call_tool(name: str, arguments: dict[str, Any]) -> list[Any]:
        skill = skills.get(name)
        if skill is None:
            return [types.TextContent(type="text", text=f"Unknown tool '{name}'.")]
        ctx = SkillContext(
            utterance=str(arguments.get("query", "")),
            memory=memory,
            store=store,
            extras={"arguments": arguments, "session_id": "mcp"},
        )
        try:
            run_tool = getattr(skill, "run_tool", None)
            result = await (run_tool(arguments, ctx) if run_tool else skill.handle(ctx))
            text = result.response or "(no output)"
        except Exception as exc:
            logger.warning("mcp_server.tool_failed", tool=name, exc_info=True)
            text = f"Tool '{name}' failed: {exc}"
        return [types.TextContent(type="text", text=text)]

    logger.info("mcp_server.ready", skills=sorted(skills))
    try:
        async with stdio_server() as (read, write):
            await server.run(read, write, server.create_initialization_options())
    finally:
        await store.close()
