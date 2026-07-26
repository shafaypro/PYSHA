# Changelog

All notable changes to PYSHA are documented here. Versioning follows
[semver](https://semver.org); dates are UTC.

## 2.5.0 — 2026-07-26

### Added
- **Semantic memory** — pluggable embedding engines (new `pysha.engines.embedding`
  entry-point group with OpenAI and Ollama backends; `PYSHA_EMBEDDING_ENGINE`).
  Facts are embedded on write; search becomes hybrid — BM25 and cosine
  similarity merged with reciprocal-rank fusion — so "automobile" finds the
  fact about your car. Lexical-only search remains the default.
- **`pysha ask`** — one-shot question from the shell (`--json` for scripting).
- **Session export** — `GET /api/sessions/{id}/export` as Markdown (download)
  or JSON, plus a ⬇ button in the web UI's Chats card.
- **Skill template** — `examples/skill-template/`: a complete, installable
  third-party skill package to copy and rename.

## 2.4.0 — 2026-07-26

### Added
- **Ranked memory search** — fact and message search now uses BM25 relevance
  ranking (pure Python, no dependencies) instead of substring matching, so
  multi-word queries find related memories without exact overlap.
- **Web rate limiting** — `PYSHA_WEB_RATE_LIMIT` (requests/minute) applies a
  token-bucket limit per client on HTTP and per connection on the WebSocket;
  `/healthz` stays exempt for liveness probes.
- **Server-side STT bridge** — `POST /api/transcribe` transcribes uploaded
  audio with the configured STT engine; the web UI's mic button falls back to
  MediaRecorder + upload in browsers without the SpeechRecognition API.
- **Committed end-to-end browser test** — `tests/test_e2e_browser.py` boots a
  real server and drives Chromium through a chat round-trip (auto-skipped
  when Playwright isn't installed).

## 2.3.0 — 2026-07-24

### Added
- **Streaming replies** — tokens stream live over the WebSocket (`agent.delta`
  events / `delta` frames) from the Anthropic and OpenAI engines, in both
  agent and classic modes.
- **Multi-session conversations** — sessions persist with auto-titles;
  create, switch, rename, and delete via `/api/sessions` and the new Chats
  sidebar in the web UI.
- **PYSHA as an MCP server** — `pysha serve-mcp` exposes every skill over
  stdio to any MCP client (Claude Desktop, IDE agents, …).
- **Reminders skill** — persistent one-off reminders that survive restarts
  and fire as web-UI toasts (optionally spoken).
- **Unit-conversion skill** — length, mass, volume, temperature, data, speed.
- **Turn cancellation** — a Stop button in the web UI aborts the running
  agent turn.
- **`pysha doctor`** — readiness report: engines, keys, optional deps,
  database, skills, and MCP connectivity.
- **Rolling conversation digest** — turns evicted from the context window are
  condensed and kept in the LLM context instead of dropped.
- **User profile memory** — facts saved under `profile:` keys are injected
  into every future conversation's system prompt.
- **Notes search** — keyword search across everything stored.
- **Web hardening** — optional `PYSHA_WEB_TOKEN` bearer auth on pages, API,
  and WebSocket; `/metrics` endpoint (Prometheus text format).
- **Release automation** — tag-triggered PyPI publishing workflow.

### Changed
- Tool calls within one agent turn now execute **in parallel**; each tool
  call is bounded by `PYSHA_TOOL_TIMEOUT` (default 30 s).
- MCP servers reconnect automatically after transport failures (per-server
  connection stacks).
- Repeated agent-loop failures (e.g. a local model without tool support)
  fall back to classic routing for the rest of the session instead of
  erroring every turn.
- Docker image includes the MCP extra; compose file documents the Ollama
  side-car setup.

## 2.2.0 — 2026-07-24

- MCP (Model Context Protocol) client support: external tool servers over
  stdio or streamable HTTP via `PYSHA_MCP_SERVERS`.
- Web UI: browser voice input, spoken replies, chat history restore, MCP
  tools sidebar; in-app Architecture view; `docs/ARCHITECTURE.md`.

## 2.1.0 — 2026-07-24

- AI-agent core: LLM-driven tool calling over all skills (Anthropic, OpenAI,
  Ollama), with live `agent.tool_call` / `agent.tool_result` events.
- Redesigned web UI: agent activity trace, dark/light themes, status sidebar.
- Calculator and notes skills; graceful engine-startup degradation.

## 2.0.0

- Ground-up rewrite: async Python 3.11+, pluggable STT/TTS/LLM engines via
  entry points, skills system, SQLite + sliding-window memory, FastAPI web
  UI, Rich terminal UI, Docker packaging.
