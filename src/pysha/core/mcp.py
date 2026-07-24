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

import contextlib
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


class MCPToolError(RuntimeError):
    """A tool executed but reported an error (no transport problem)."""


class MCPManager:
    """Connects to configured MCP servers and exposes their tools to the agent.

    Satisfies the :class:`~pysha.core.agent.ToolProvider` protocol:
    ``tools()`` lists every discovered tool (namespaced ``<server>__<tool>``)
    and ``call()`` routes an invocation to the right server.

    Each server gets its own connection stack, so a crashed or hung server can
    be reconnected independently — a failed transport call triggers one
    automatic reconnect + retry before the error is surfaced.
    """

    def __init__(self, configs: list[MCPServerConfig]) -> None:
        self._configs = {c.name: c for c in configs}
        self._stacks: dict[str, AsyncExitStack] = {}
        self._sessions: dict[str, Any] = {}
        self._server_tools: dict[str, list[ToolSpec]] = {}
        self._routes: dict[str, tuple[str, str]] = {}  # public name -> (server, tool)

    async def start(self) -> None:
        """Connect to every configured server; failures skip that server."""
        try:
            import mcp  # noqa: F401
        except ImportError as exc:
            raise RuntimeError("Install the MCP extra:  pip install 'pysha[mcp]'") from exc
        for name in self._configs:
            try:
                await self._connect(name)
            except Exception:
                logger.warning("mcp.server_failed", server=name, exc_info=True)

    async def _connect(self, name: str) -> None:
        """(Re)connect one server, refreshing its tool inventory."""
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        cfg = self._configs[name]
        await self._close_server(name)
        stack = AsyncExitStack()
        try:
            if cfg.url:
                from mcp.client.streamable_http import streamablehttp_client

                read, write, _ = await stack.enter_async_context(streamablehttp_client(cfg.url))
            else:
                read, write = await stack.enter_async_context(
                    stdio_client(
                        StdioServerParameters(command=cfg.command, args=cfg.args, env=cfg.env)
                    )
                )
            session = await stack.enter_async_context(ClientSession(read, write))
            await session.initialize()
            listed = await session.list_tools()
        except BaseException:
            with contextlib.suppress(Exception):
                await stack.aclose()
            raise
        self._stacks[name] = stack
        self._sessions[name] = session
        self._routes = {p: r for p, r in self._routes.items() if r[0] != name}
        specs: list[ToolSpec] = []
        for tool in listed.tools:
            public = _NAME_RE.sub("_", f"{name}__{tool.name}")[:64]
            self._routes[public] = (name, tool.name)
            specs.append(
                ToolSpec(
                    name=public,
                    description=f"[MCP:{name}] {tool.description or tool.name}",
                    input_schema=tool.inputSchema or {"type": "object", "properties": {}},
                )
            )
        self._server_tools[name] = specs
        logger.info("mcp.server_connected", server=name, tools=len(specs))

    async def _close_server(self, name: str) -> None:
        stack = self._stacks.pop(name, None)
        self._sessions.pop(name, None)
        if stack is not None:
            with contextlib.suppress(Exception):
                await stack.aclose()

    async def stop(self) -> None:
        for name in list(self._stacks):
            await self._close_server(name)
        self._server_tools.clear()
        self._routes.clear()

    # ------------------------------------------------------------- ToolProvider

    def tools(self) -> list[ToolSpec]:
        return [spec for specs in self._server_tools.values() for spec in specs]

    async def call(self, name: str, arguments: dict[str, Any]) -> str:
        server, tool = self._routes[name]
        session = self._sessions.get(server)
        if session is None:
            await self._connect(server)
            session = self._sessions[server]
        try:
            result = await session.call_tool(tool, arguments)
        except Exception:
            logger.warning("mcp.transport_error_reconnecting", server=server, tool=tool)
            await self._connect(server)
            result = await self._sessions[server].call_tool(tool, arguments)
        return self._extract(result)

    @staticmethod
    def _extract(result: Any) -> str:
        parts = [c.text for c in result.content if getattr(c, "type", "") == "text"]
        text = "\n".join(parts) or "(no output)"
        if getattr(result, "isError", False):
            raise MCPToolError(text)
        return text
