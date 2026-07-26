"""PYSHA command-line interface."""

from __future__ import annotations

import asyncio
import contextlib

import click

from pysha import __version__
from pysha.app import Assistant
from pysha.config import load_settings
from pysha.utils.logging import configure_logging


@click.group(context_settings={"help_option_names": ["-h", "--help"]})
@click.version_option(__version__, prog_name="pysha")
def cli() -> None:
    """PYSHA v2 — a modular, AI-powered virtual assistant."""


@cli.command("chat")
@click.option("--speak/--no-speak", default=False, help="Speak replies aloud.")
def chat_cmd(speak: bool) -> None:
    """Start an interactive text chat."""
    asyncio.run(_run_chat(speak=speak, voice=False))


@cli.command("listen")
def listen_cmd() -> None:
    """Start a voice-driven conversation using your microphone."""
    asyncio.run(_run_chat(speak=True, voice=True))


@cli.command("ask")
@click.argument("question")
@click.option("--json", "as_json", is_flag=True, help="Print the reply as JSON.")
def ask_cmd(question: str, as_json: bool) -> None:
    """Ask a single question and exit — for scripting and shell pipelines."""
    asyncio.run(_run_ask(question, as_json=as_json))


async def _run_ask(question: str, *, as_json: bool) -> None:
    import json as jsonlib

    settings = load_settings()
    configure_logging("WARNING")  # keep output clean; logs go to stderr anyway
    assistant = Assistant(settings)
    await assistant.start()
    try:
        reply = await assistant.handle_text(question)
    finally:
        await assistant.stop()
    click.echo(jsonlib.dumps({"reply": reply}) if as_json else reply)


@cli.command("web")
@click.option("--host", default=None, help="Override host (default from config).")
@click.option("--port", default=None, type=int, help="Override port (default from config).")
def web_cmd(host: str | None, port: int | None) -> None:
    """Serve the web UI."""
    settings = load_settings()
    configure_logging(settings.log_level)
    try:
        import uvicorn
    except ImportError as exc:  # pragma: no cover
        raise click.ClickException("Install the web extra: pip install 'pysha[web]'") from exc
    from pysha.ui.web import build_app

    assistant = Assistant(settings)
    app = build_app(assistant)
    uvicorn.run(app, host=host or settings.web_host, port=port or settings.web_port)


@cli.command("serve-mcp")
def serve_mcp_cmd() -> None:
    """Expose PYSHA's skills as an MCP server over stdio."""
    settings = load_settings()
    configure_logging(settings.log_level)
    from pysha.mcp_server import serve_stdio

    asyncio.run(serve_stdio(settings))


@cli.command("doctor")
def doctor_cmd() -> None:
    """Check configuration, dependencies, and connectivity; print a readiness report."""
    asyncio.run(_run_doctor())


async def _run_doctor() -> None:
    import importlib.util

    from rich.console import Console
    from rich.table import Table

    from pysha.core.mcp import MCPManager, parse_mcp_config
    from pysha.core.memory import MemoryStore
    from pysha.core.plugin import PluginLoader

    console = Console()
    table = Table(title="pysha doctor", header_style="bold cyan")
    table.add_column("check")
    table.add_column("status")
    table.add_column("detail")
    problems = 0

    def row(check: str, ok: bool | None, detail: str = "") -> None:
        nonlocal problems
        marks = {True: "[green]✓[/green]", None: "[yellow]—[/yellow]", False: "[red]✗[/red]"}
        mark = marks[ok]
        if ok is False:
            problems += 1
        table.add_row(check, mark, detail)

    try:
        settings = load_settings()
        row("settings", True, f"llm={settings.llm_engine} stt={settings.stt_engine} "
            f"tts={settings.tts_engine} agent_mode={settings.agent_mode}")
    except Exception as exc:
        row("settings", False, str(exc))
        console.print(table)
        raise SystemExit(1) from exc

    # engine plugins resolvable
    for kind, name in (
        ("stt", settings.stt_engine),
        ("tts", settings.tts_engine),
        ("llm", settings.llm_engine),
    ):
        available = PluginLoader.list_plugins(f"pysha.engines.{kind}")
        row(f"{kind} engine '{name}'", name in available,
            "registered" if name in available else f"available: {', '.join(sorted(available))}")

    # API keys for the selected LLM
    if settings.llm_engine == "anthropic":
        row("anthropic api key", bool(settings.anthropic_api_key),
            "set" if settings.anthropic_api_key else "PYSHA_ANTHROPIC_API_KEY missing")
    elif settings.llm_engine == "openai":
        row("openai api key", bool(settings.openai_api_key),
            "set" if settings.openai_api_key else "PYSHA_OPENAI_API_KEY missing")

    # optional dependencies
    for label, module, extra in (
        ("anthropic sdk", "anthropic", "llm-anthropic"),
        ("openai sdk", "openai", "llm-openai"),
        ("ollama sdk", "ollama", "llm-ollama"),
        ("web (fastapi)", "fastapi", "web"),
        ("mcp", "mcp", "mcp"),
    ):
        installed = importlib.util.find_spec(module) is not None
        row(label, True if installed else None,
            "installed" if installed else f"pip install 'pysha\\[{extra}]'")

    # data dir + database
    try:
        store = MemoryStore(settings.db_path)
        await store.open()
        await store.close()
        row("database", True, str(settings.db_path))
    except Exception as exc:
        row("database", False, str(exc))

    # skills
    skills = PluginLoader.load_all("pysha.skills")
    row("skills", bool(skills), ", ".join(sorted(skills)) or "none discovered")

    # MCP servers
    configs = parse_mcp_config(settings.mcp_servers)
    if not settings.mcp_servers.strip():
        row("mcp servers", None, "not configured")
    elif not configs:
        row("mcp servers", False, "PYSHA_MCP_SERVERS set but invalid JSON")
    elif importlib.util.find_spec("mcp") is None:
        row("mcp servers", False, "configured but mcp package missing")
    else:
        manager = MCPManager(configs)
        try:
            async with asyncio.timeout(15):
                await manager.start()
            tools = manager.tools()
            row("mcp servers", bool(tools),
                f"{len(tools)} tool(s) from {len(configs)} server(s)"
                if tools else "no tools discovered — check server configs")
        except Exception as exc:
            row("mcp servers", False, str(exc))
        finally:
            with contextlib.suppress(Exception):
                await manager.stop()

    console.print(table)
    if problems:
        console.print(f"[red]{problems} problem(s) found.[/red]")
        raise SystemExit(1)
    console.print("[green]All good — pysha is ready.[/green]")


@cli.command("plugins")
def plugins_cmd() -> None:
    """List discovered engines and skills."""
    from rich.console import Console
    from rich.table import Table

    from pysha.core.plugin import PluginLoader

    console = Console()
    for group in ("pysha.engines.stt", "pysha.engines.tts", "pysha.engines.llm", "pysha.skills"):
        table = Table(title=group, header_style="bold cyan")
        table.add_column("name")
        table.add_column("target")
        for name, ep in PluginLoader.list_plugins(group).items():
            table.add_row(name, ep.value)
        console.print(table)


async def _run_chat(*, speak: bool, voice: bool) -> None:
    settings = load_settings()
    configure_logging(settings.log_level)
    assistant = Assistant(settings)
    await assistant.start()
    try:
        from pysha.ui.cli import CLI

        await CLI(assistant).chat_loop(speak=speak, voice=voice)
    finally:
        await assistant.stop()


def main() -> None:
    cli()


if __name__ == "__main__":
    main()
