# PYSHA Architecture

This document describes how PYSHA is put together: the runtime layers, the
agent loop, the plugin system, and the design of the web interface. For
plugin authoring specifics see [PLUGINS.md](./PLUGINS.md).

---

## Layer overview

```
┌──────────────────────────────────────────────────────────────┐
│  Interfaces                                                  │
│  · Web UI (FastAPI + WebSocket, single-page app)             │
│  · Terminal UI (Rich)                                        │
│  · REST (/chat, /api/status, /api/history)                   │
└──────────────────────────┬───────────────────────────────────┘
                           ▼
┌──────────────────────────────────────────────────────────────┐
│  Assistant orchestrator (src/pysha/app.py)                   │
│  · session lifecycle       · conversation memory             │
│  · event bus               · engine + skill registry         │
└──────────┬──────────────────────────────┬────────────────────┘
           ▼                              ▼
┌─────────────────────┐        ┌─────────────────────────────┐
│  Agent loop         │        │  Classic routing (fallback) │
│  (core/agent.py)    │        │  regex triggers → one skill │
└──────────┬──────────┘        └─────────────────────────────┘
           ▼
┌──────────────────────────────────────────────────────────────┐
│  Tools                                                       │
│  · Skills (pysha.skills entry points)                        │
│  · MCP servers (core/mcp.py — stdio / streamable HTTP)       │
└──────────────────────────────────────────────────────────────┘
```

Supporting engines — STT, TTS, and LLM — are discovered through Python
entry-point groups and satisfy the protocols in `core/engine.py`. The
orchestrator never imports a concrete engine.

## Request flow

1. An interface delivers an utterance to `Assistant.handle_text`.
2. The utterance is appended to short-term memory (a 7-item sliding window)
   and persisted to SQLite.
3. **Agent mode** (default when the LLM supports tool calling): the
   `AgentRunner` sends the conversation plus a tool catalogue — every skill
   and every connected MCP tool — to the LLM, executes the tool calls it
   requests, feeds results back, and repeats until the model produces a final
   answer (bounded by `PYSHA_AGENT_MAX_ITERATIONS`).
4. **Classic mode** (no tool-capable LLM, or `PYSHA_AGENT_MODE=false`):
   skill regex triggers are checked for a fast-path match; unmatched input
   goes to the LLM as plain chat.
5. The reply is stored, emitted on the event bus, and returned to the
   interface (optionally spoken through the TTS engine).

Every agent step publishes events (`agent.step`, `agent.tool_call`,
`agent.tool_result`, `agent.done`) that interfaces subscribe to for live
progress display.

## Tool sources

- **Skills** are in-process plugins. Each exposes a `description`, optional
  regex `triggers` (classic mode), and — for richer agent integration — an
  optional JSON Schema `input_schema` plus `run_tool()` entry point. Skills
  without these are wrapped with a default `{"query": string}` schema.
- **MCP servers** are external processes or endpoints speaking the Model
  Context Protocol. `MCPManager` connects at startup (stdio or streamable
  HTTP), lists each server's tools, and namespaces them as
  `<server>__<tool>`. They implement the same `ToolProvider` contract the
  agent loop consumes, so skills and MCP tools are indistinguishable to the
  LLM.

## Web UI / UX

The web interface is a self-contained single-page app served from
`ui/web.py` — no build step, no CDN assets, one HTML document.

**Communication.** A WebSocket carries structured frames both ways:
`status` (thinking/idle), `tool_call` and `tool_result` (agent activity),
`reply`, and `error`. The client reconnects automatically and restores the
session's history from `/api/history` on load.

**Design language.** A small token set (`--bg`, `--panel`, `--accent`, …)
drives both themes; the dark/light toggle swaps tokens on the root element
and persists to `localStorage`. Type is set in a serif face for content with
a sans-serif for UI chrome; motion is limited to short entrance and pulse
animations.

**Key surfaces.**

| Surface | Purpose |
|---|---|
| Chat log | User/assistant bubbles with lightweight markdown rendering |
| Activity trace | Inline, per-request list of tool calls and results as the agent works |
| Sidebar | Mode badge, engine/model info, skill and MCP tool inventory |
| Architecture modal | Live diagram of the layers above, populated from `/api/status` |
| Composer | Autosizing input, suggestion chips, voice input (browser speech recognition) |
| Speak toggle | Spoken replies via browser speech synthesis |

**Accessibility & fallbacks.** Voice controls hide themselves when the
browser lacks the APIs; the UI works with the keyboard alone (Enter to send,
Shift+Enter for newlines, Escape closes the modal); themes honor the OS
preference on first visit.

## Persistence

- `~/.pysha/pysha.sqlite3` — conversation log (per session) and a `facts`
  table used by the notes skill for durable memory.
- Short-term context is process-local: the last seven exchanges are sent to
  the LLM as conversation history.

## Configuration

All settings are environment variables prefixed `PYSHA_` (or a `.env`
file), validated by Pydantic in `config.py`. See `.env.example` for the
full annotated list.
