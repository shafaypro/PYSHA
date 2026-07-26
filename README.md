# PYSHA v2

> **A modular, agentic AI assistant with pluggable engines for speech, language, and automation.**

[![CI](https://github.com/shafaypro/pysha/actions/workflows/ci.yml/badge.svg)](https://github.com/shafaypro/pysha/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/python-3.11%2B-blue)
![License](https://img.shields.io/badge/license-MIT-green)

PYSHA started in 2017 as a student project stitched together around Google STT,
`pyttsx`, ChatterBot, and a hundred small HTML-scraping hacks.  Version 2 is a
ground-up rewrite that keeps the original spirit — a voice-first, pluggable,
"do-stuff-for-me" assistant — but modernises every layer: async Python 3.11+,
an **AI-agent core with native tool calling**, neural TTS, Whisper STT, a typed
plugin system, a modern FastAPI web UI with live agent tracing, a Rich terminal
UI, and Docker packaging.

---

## Highlights

- **AI agent core** — the LLM sees every skill as a callable tool and plans
  multi-step tool use before answering (*"weather in Paris and remember I like
  it warm"* → weather tool → notes tool → one synthesized reply). Falls back
  to classic regex routing automatically when the model lacks tool support.
- **LLM-powered** — drop-in support for **Anthropic Claude** (default:
  `claude-opus-4-8`), **OpenAI GPT**, or local models via **Ollama** — all
  three with native tool/function calling.
- **MCP both ways** — connect any [Model Context Protocol](https://modelcontextprotocol.io)
  server (filesystem, GitHub, Slack, databases, …) and the agent uses its tools
  alongside built-in skills (stdio + streamable HTTP, with automatic
  reconnection) — or run `pysha serve-mcp` to expose PYSHA's own skills to
  Claude Desktop, IDEs, and other agents.
- **Modern web UI** — streaming replies (token by token), multi-chat sessions
  with history, a Stop button that cancels the running turn, live
  agent-activity trace, dark/light themes, in-browser voice input and spoken
  replies, reminder toasts, and a status sidebar — zero external assets.
  Optional bearer-token auth (`PYSHA_WEB_TOKEN`) and a Prometheus `/metrics`
  endpoint for real deployments.
- **Modular engines** — every STT, TTS, and LLM backend is a plugin.
- **Open core, closed extensions** — third-party engines can ship under any
  license via Python entry-points. No fork required.
- **Skill-based commands** — weather, Wikipedia, Wolfram Alpha, web search,
  news, system control, date/time, calculator, persistent notes. Add your own
  with ~30 lines of code.
- **Voice or text** — speak to it, type to it, or call it from HTTP / WebSocket.
- **Layered memory** — async SQLite long-term store, a 7-item sliding context
  window (a nod to Miller's Law, carried over from v1) with a rolling digest
  of older turns, and `profile:` facts that follow the user into every future
  conversation. Memory search is BM25-ranked by default and **semantic** when
  an embedding engine is configured (`PYSHA_EMBEDDING_ENGINE=openai|ollama`) —
  hybrid lexical + vector retrieval with rank fusion.
- **First-class observability** — structured logging (`structlog`) and an
  async event bus streaming every agent step to UIs and telemetry.
- **Typed, tested, packaged** — Pydantic settings, `pyproject.toml`,
  `pytest`/`ruff`/`mypy`, Docker, GitHub Actions.

---

## Architecture

```
┌────────────────┐   text / voice   ┌────────────────────────────────────┐
│  CLI / Web UI  │ ────────────────▶│            Assistant               │
└────────────────┘                  │  (orchestrator + EventBus + memory)│
      ▲  live agent events          └──────┬──────────────┬──────────────┘
      └────────────────────────────────────┤              │
                                           ▼              │
                                  ┌─────────────────┐     │
                                  │   AgentRunner   │     │  (classic regex
                                  │ LLM ⇄ tool loop │     │   fallback path)
                                  └──────┬──────────┘     │
                 ┌─────────────────────────┤              ├─────────────────┐
                 ▼                         ▼              ▼                 ▼
          ┌────────────┐           ┌──────────────┐ ┌───────────┐   ┌───────────────┐
          │ STT Engine │           │  TTS Engine  │ │ LLM Engine│   │ Skills = Tools│
          │ (protocol) │           │  (protocol)  │ │ (protocol)│   │  (protocol)   │
          └────────────┘           └──────────────┘ └───────────┘   └───────────────┘
          whisper · google           edge · pyttsx   anthropic        weather · news
          *your-engine*              *your-engine*   openai · ollama  notes · calc …
                                                     *your-engine*    *your-skill*
```

Everything below the protocol line is a **plugin** discovered at runtime via
entry-point groups. The assistant itself never imports a specific engine.
The full guide — including the request flow and the web UI's design — lives
in [docs/ARCHITECTURE.md](./docs/ARCHITECTURE.md), and the web UI ships an
interactive version: the **Architecture** button in the sidebar opens a live
diagram populated with your actual engines, skills, and MCP servers.

### Agent mode

When the configured LLM supports tool calling (Anthropic, OpenAI, and Ollama
engines all do), every discovered skill is exposed to the model as a tool with
a JSON Schema. The `AgentRunner` loops `LLM → tool_calls → skills →
tool_results → LLM` (up to `PYSHA_AGENT_MAX_ITERATIONS`) and publishes
`agent.tool_call` / `agent.tool_result` events that both the web UI and the
terminal UI render live. Set `PYSHA_AGENT_MODE=false` to force the classic
regex fast-path.

### MCP tool servers

Give the agent tools beyond its built-in skills by pointing it at MCP servers:

```bash
pip install 'pysha[mcp]'
export PYSHA_MCP_SERVERS='[
  {"name": "fs", "command": "npx",
   "args": ["-y", "@modelcontextprotocol/server-filesystem", "/tmp"]},
  {"name": "remote", "url": "https://mcp.example.com/mcp"}
]'
pysha web
```

Each server's tools appear to the LLM as `<server>__<tool>` next to the
built-in skills (and in the web UI sidebar). Entries with `command` use stdio
transport; entries with `url` use streamable HTTP. A server that fails to
connect is skipped with a warning — the assistant still starts.

---

## Quickstart

### 1. Install

```bash
# Clone, create a venv, install the open-source defaults + a Claude backend:
git clone https://github.com/shafaypro/pysha && cd pysha
python -m venv .venv && source .venv/bin/activate
pip install -e ".[llm-anthropic,tts-edge,skills-web,skills-wikipedia,skills-news]"
```

### 2. Configure

```bash
cp .env.example .env
# edit .env — set PYSHA_ANTHROPIC_API_KEY at minimum.
```

### 3. Run

```bash
pysha chat          # text chat in your terminal
pysha chat --speak  # also speaks replies aloud
pysha ask "…"       # one-shot question for scripts (--json for pipelines)
pysha listen        # voice conversation via microphone
pysha web           # FastAPI + WebSocket UI at http://127.0.0.1:8000
pysha serve-mcp     # expose PYSHA's skills as an MCP server (stdio)
pysha doctor        # readiness report: config, keys, deps, DB, MCP
pysha plugins       # show every discovered engine / skill
```

---

## Configuration

All settings are environment variables with the `PYSHA_` prefix, or in a
`.env` file in the working directory.

| Key | Default | Description |
|---|---|---|
| `PYSHA_STT_ENGINE` | `google` | STT plugin name |
| `PYSHA_TTS_ENGINE` | `edge` | TTS plugin name |
| `PYSHA_LLM_ENGINE` | `anthropic` | LLM plugin name |
| `PYSHA_ANTHROPIC_API_KEY` | — | Claude API key |
| `PYSHA_ANTHROPIC_MODEL` | `claude-opus-4-8` | Claude model |
| `PYSHA_OPENAI_API_KEY` | — | OpenAI API key |
| `PYSHA_OLLAMA_BASE_URL` | `http://localhost:11434` | Local Ollama host |
| `PYSHA_AGENT_MODE` | `true` | LLM plans and calls skills as tools |
| `PYSHA_AGENT_MAX_ITERATIONS` | `8` | Max LLM↔tool round-trips per request |
| `PYSHA_MCP_SERVERS` | — | JSON array of MCP tool servers |
| `PYSHA_TOOL_TIMEOUT` | `30` | Seconds before a tool call is aborted |
| `PYSHA_AGENT_STREAM` | `true` | Stream reply tokens live |
| `PYSHA_WEB_TOKEN` | — | Bearer token protecting the web UI/API |
| `PYSHA_WEB_RATE_LIMIT` | `0` (off) | Max requests/minute per client |
| `PYSHA_TTS_VOICE` | `en-US-AriaNeural` | Edge TTS voice |
| `PYSHA_WOLFRAM_APP_ID` | — | Wolfram Alpha key |
| `PYSHA_WEB_HOST` / `PYSHA_WEB_PORT` | `127.0.0.1:8000` | Web UI bind |

See `src/pysha/config.py` for the full list.

---

## Writing a plugin (open or closed source)

PYSHA's core is MIT-licensed. **Your plugin is not.**  You can ship it under any
license you like — GPL, Apache, proprietary, commercial — and PYSHA will discover
it automatically if you declare an entry-point.

### Example: a custom STT engine

```python
# my_package/stt.py
from pysha.core.engine import STTEngine, Transcript

class MyCompanySTT:
    name = "my-company-stt"

    async def start(self):  ...
    async def stop(self):   ...

    async def transcribe(self, audio_bytes, *, language="en") -> Transcript:
        # call your proprietary service here
        return Transcript(text="hello world")

    async def stream(self, *, language="en"):
        yield Transcript(text="streamed chunk")
```

```toml
# my_package/pyproject.toml
[project.entry-points."pysha.engines.stt"]
my-company-stt = "my_package.stt:MyCompanySTT"
```

Then:

```bash
pip install my-package                 # your proprietary wheel
PYSHA_STT_ENGINE=my-company-stt pysha chat
```

The same pattern works for `pysha.engines.tts`, `pysha.engines.llm`, and
`pysha.skills`.  See `docs/PLUGINS.md` for a full authoring guide.

---

## Skills

Built-in skills (all optional, installed with extras):

| Skill | Trigger examples | Extra |
|---|---|---|
| `datetime_skill` | *"what's the time?"* · *"today's date"* | — |
| `weather` | *"weather in Paris"* · *"temperature in Tokyo"* | — (uses Open-Meteo) |
| `wikipedia` | *"tell me about quantum physics"* | `skills-wikipedia` |
| `web_search` | *"search for site reliability engineering"* | `skills-web` |
| `news` | *"what's in the news?"* · *"headlines"* | `skills-news` |
| `wolfram` | *"compute integral of sin(x) dx"* | `skills-wolfram` |
| `system_control` | *"open calculator"* · *"close chrome"* | `skills-system` |
| `calculator` | *"calculate sqrt(2) * 17"* · *"what is 12% of 1840"* | — |
| `notes` | *"remember my wifi password is …"* · *"what do you remember about …"* | — |
| `reminders` | *"remind me to stretch in 20 minutes"* · *"list my reminders"* | — |
| `unit_convert` | *"convert 5 km to miles"* · *"convert 72 f to c"* | — |

In **agent mode** the LLM chooses skills itself (and can chain several per
request); the trigger regexes above are the classic-mode fast-path. Unmatched
utterances fall through to the configured LLM either way.

### Skills as tools

A skill can opt into richer agent integration with two optional attributes:

```python
class MySkill:
    name = "my_skill"
    description = "Shown to the LLM — say when to use it."
    triggers = [r"\bmy skill\b"]          # classic-mode fast path
    input_schema = {                       # JSON Schema for agent mode
        "type": "object",
        "properties": {"city": {"type": "string"}},
        "required": ["city"],
    }

    async def run_tool(self, arguments, ctx):   # agent-mode entry point
        return SkillResult(response=f"...{arguments['city']}...")

    async def handle(self, ctx):                # classic-mode entry point
        ...
```

Skills that declare neither still work in both modes — the agent wraps them
with a default `{"query": string}` schema.

---

## Docker

```bash
docker build -t pysha .
docker run --rm -it --env-file .env -p 8000:8000 pysha
# or
docker compose up
```

---

## Development

```bash
pip install -e ".[dev]"
ruff check src tests
pytest -q
```

```
src/pysha/
├── __main__.py          # CLI entry
├── app.py               # Assistant orchestrator
├── config.py            # Pydantic settings
├── core/                # Protocols, agent runner, plugin loader, event bus, memory
├── engines/
│   ├── stt/             # whisper, google, (your-engine)
│   ├── tts/             # edge, pyttsx, (your-engine)
│   └── llm/             # anthropic, openai, ollama, (your-engine)
├── skills/              # datetime, weather, wikipedia, wolfram, …
├── ui/                  # cli.py (Rich), web.py (FastAPI)
└── utils/
```

---

## Migrating from v1

The v1 monolith (2123-line `__PYSHA.py` et al.) has been preserved under
[`legacy/`](./legacy/) so old behaviours remain inspectable and reusable.
Features you relied on in v1 map to v2 as follows:

| v1 module | v2 equivalent |
|---|---|
| `__Voice.py` + `pyttsx` | `engines.tts.edge` / `engines.tts.pyttsx` |
| `speech_recognition` | `engines.stt.google` / `engines.stt.whisper` |
| `ChatterBot` corpus | LLM (Anthropic / OpenAI / Ollama) |
| `_WolFrameAlphaClass.py` | `skills.wolfram` |
| `_YouTube.py`, `__github.py`, … | `skills.web_search` (or custom skill) |
| `__shorttermmemory.py` (7 ± 2) | `core.memory.ConversationMemory` |
| `_dbdata.py` (SQLite) | `core.memory.MemoryStore` (async) |
| Tkinter `__init__.py` | `ui.cli` (Rich) + `ui.web` (FastAPI) |

---

## Licensing

- **Core (this repository):** MIT — free for open-source and commercial use.
- **Plugins:** author's choice.  Proprietary, closed-source engines are a
  first-class citizen: install the wheel, set the env var, run PYSHA.

See [`LICENSE`](./LICENSE) for the full dual-licensing notice.

---

## Credits

Originally created in 2017 by **Shafay** as an undergraduate project.
v2.0 is a modernising rewrite — new stack, new architecture, same spirit.
