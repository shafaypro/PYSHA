"""MCP (Model Context Protocol) client integration.

Connects PYSHA's agent to external MCP tool servers — filesystem, GitHub,
Slack, databases, or anything else speaking MCP — and exposes their tools to
the LLM alongside built-in skills.

Configure via ``PYSHA_MCP_SERVERS`` (JSON array)::

    PYSHA_MCP_SERVERS='[
      {"name": "fs", "command": "npx",
       "args": ["-y", "@modelcontextprotocol/server-filesystem", "/tmp"]},
      {"name": "remote", "url": "https://mcp.example.com/mcp"}
    ]'

Entries with ``command`` use stdio transport; entries with ``url`` use
streamable HTTP.  Requires the optional dependency:
``pip install 'pysha[mcp]'``.
"""

from __future__ import annotations

import json
import re
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from typing import Any

import structlog

from pysha.core.engine import ToolSpec

logger = structlog.get_logger(__name__)

_NAME_RE = re.compile(r"[^a-zA-Z0-9_-]")


@dataclass(slots=True)
class MCPServerConfig:
    """One configured MCP server (stdio via ``command`` or HTTP via ``url``)."""

    name: str
    command: str = ""
    args: list[str] = field(default_factory=list)
    env: dict[str, str] | None = None
    url: str = ""


def parse_mcp_config(raw: str) -> list[MCPServerConfig]:
    """Parse the ``PYSHA_MCP_SERVERS`` JSON string; invalid input yields []."""
    raw = (raw or "").strip()
    if not raw:
        return []
    try:
        entries = json.loads(raw)
        assert isinstance(entries, list)
    except (json.JSONDecodeError, AssertionError):
        logger.warning("mcp.config_invalid", raw=raw[:120])
        return []
    configs: list[MCPServerConfig] = []
    for i, entry in enumerate(entries):
        if not isinstance(entry, dict):
            continue
        name = _NAME_RE.sub("_", str(entry.get("name") or f"server{i}"))
        cfg = MCPServerConfig(
            name=name,
            command=str(entry.get("command", "")),
            args=[str(a) for a in entry.get("args", [])],
            env={str(k): str(v) for k, v in entry.get("env", {}).items()} or None,
            url=str(entry.get("url", "")),
        )
        if cfg.command or cfg.url:
            configs.append(cfg)
        else:
            logger.warning("mcp.config_entry_skipped", name=name, reason="no command or url")
    return configs


class MCPManager:
    """Connects to configured MCP servers and exposes their tools to the agent.

    Satisfies the :class:`~pysha.core.agent.ToolProvider` protocol:
    ``tools()`` lists every discovered tool (namespaced ``<server>__<tool>``)
    and ``call()`` routes an invocation to the right server.
    """

    def __init__(self, configs: list[MCPServerConfig]) -> None:
        self._configs = configs
        self._stack = AsyncExitStack()
        self._sessions: dict[str, Any] = {}
        self._tools: list[ToolSpec] = []
        self._routes: dict[str, tuple[str, str]] = {}  # public name -> (server, tool)

    async def start(self) -> None:
        """Connect to every configured server; failures skip that server."""
        try:
            from mcp import ClientSession, StdioServerParameters  # type: ignore
            from mcp.client.stdio import stdio_client  # type: ignore
        except ImportError as exc:
            raise RuntimeError("Install the MCP extra:  pip install 'pysha[mcp]'") from exc

        for cfg in self._configs:
            try:
                if cfg.url:
                    from mcp.client.streamable_http import (  # type: ignore
                        streamablehttp_client,
                    )

                    read, write, _ = await self._stack.enter_async_context(
                        streamablehttp_client(cfg.url)
                    )
                else:
                    read, write = await self._stack.enter_async_context(
                        stdio_client(
                            StdioServerParameters(
                                command=cfg.command, args=cfg.args, env=cfg.env
                            )
                        )
                    )
                session = await self._stack.enter_async_context(ClientSession(read, write))
                await session.initialize()
                listed = await session.list_tools()
                self._sessions[cfg.name] = session
                for tool in listed.tools:
                    public = _NAME_RE.sub("_", f"{cfg.name}__{tool.name}")[:64]
                    self._routes[public] = (cfg.name, tool.name)
                    self._tools.append(
                        ToolSpec(
                            name=public,
                            description=f"[MCP:{cfg.name}] {tool.description or tool.name}",
                            input_schema=tool.inputSchema
                            or {"type": "object", "properties": {}},
                        )
                    )
                logger.info("mcp.server_connected", server=cfg.name, tools=len(listed.tools))
            except Exception:
                logger.warning("mcp.server_failed", server=cfg.name, exc_info=True)

    async def stop(self) -> None:
        await self._stack.aclose()
        self._sessions.clear()
        self._tools.clear()
        self._routes.clear()

    # ------------------------------------------------------------- ToolProvider

    def tools(self) -> list[ToolSpec]:
        return list(self._tools)

    async def call(self, name: str, arguments: dict[str, Any]) -> str:
        server, tool = self._routes[name]
        result = await self._sessions[server].call_tool(tool, arguments)
        parts = [c.text for c in result.content if getattr(c, "type", "") == "text"]
        text = "\n".join(parts) or "(no output)"
        if getattr(result, "isError", False):
            raise RuntimeError(text)
        return text
