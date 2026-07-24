"""FastAPI web interface — REST + WebSocket chat with live agent activity.

The single-page UI streams structured frames over the WebSocket:

- ``{"type": "status", "state": "thinking" | "idle"}``
- ``{"type": "tool_call", "name", "arguments"}`` — agent picked a tool
- ``{"type": "tool_result", "name", "result", "is_error"}``
- ``{"type": "reply", "content"}`` — final assistant answer
- ``{"type": "error", "message"}``

Install with: ``pip install 'pysha[web]'``
Run via: ``pysha web``
"""

from __future__ import annotations

import contextlib
import json
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from pysha.app import Assistant
    from pysha.core.events import Event

# Imported at module level (guarded) so FastAPI can resolve endpoint
# annotations like ``WebSocket`` under ``from __future__ import annotations``.
try:  # pragma: no cover - exercised via build_app
    from fastapi import FastAPI, WebSocket, WebSocketDisconnect
    from fastapi.responses import HTMLResponse
    from pydantic import BaseModel
except ImportError:  # pragma: no cover
    FastAPI = None  # type: ignore[assignment,misc]


def build_app(assistant: Assistant) -> Any:
    """Construct a FastAPI application bound to *assistant*."""
    if FastAPI is None:  # pragma: no cover
        raise RuntimeError("Install the web extra: pip install 'pysha[web]'")

    app = FastAPI(title=f"{assistant.settings.assistant_name} API", version="2.1.0")

    class ChatRequest(BaseModel):
        message: str

    class ChatResponse(BaseModel):
        reply: str

    @app.on_event("startup")
    async def _startup() -> None:
        await assistant.start()

    @app.on_event("shutdown")
    async def _shutdown() -> None:
        await assistant.stop()

    @app.get("/", response_class=HTMLResponse)
    async def index() -> str:
        return _INDEX_HTML.replace("__NAME__", assistant.settings.assistant_name)

    @app.get("/healthz")
    async def health() -> dict[str, Any]:
        return {"status": "ok", "session": assistant.session_id}

    @app.get("/api/status")
    async def status() -> dict[str, Any]:
        return {
            "name": assistant.settings.assistant_name,
            "session": assistant.session_id,
            "agent_mode": assistant.agent_enabled,
            "engines": {
                "stt": assistant.stt.name if assistant.stt else None,
                "tts": assistant.tts.name if assistant.tts else None,
                "llm": assistant.llm.name if assistant.llm else None,
            },
            "model": getattr(assistant.llm, "_model", None) if assistant.llm else None,
            "skills": [
                {"name": s.name, "description": s.description}
                for s in assistant.skills.values()
            ],
            "mcp_tools": [
                {"name": t.name, "description": t.description}
                for t in (assistant.mcp.tools() if assistant.mcp else [])
            ],
        }

    @app.get("/api/history")
    async def history(limit: int = 50) -> list[dict]:
        return await assistant.store.load_session(assistant.session_id, limit=limit)

    @app.post("/chat", response_model=ChatResponse)
    async def chat(req: ChatRequest) -> ChatResponse:
        return ChatResponse(reply=await assistant.handle_text(req.message))

    @app.websocket("/ws")
    async def ws(socket: WebSocket) -> None:
        await socket.accept()

        async def forward(event: Event) -> None:
            frame: dict[str, Any] = {"type": event.name.removeprefix("agent.")}
            frame.update(event.data)
            with contextlib.suppress(Exception):
                await socket.send_text(json.dumps(frame, default=str))

        assistant.events.on("agent.tool_call", forward)
        assistant.events.on("agent.tool_result", forward)
        try:
            while True:
                raw = await socket.receive_text()
                try:
                    payload = json.loads(raw)
                    text = str(payload.get("text", ""))
                except json.JSONDecodeError:
                    text = raw
                if not text.strip():
                    continue
                await socket.send_text(json.dumps({"type": "status", "state": "thinking"}))
                try:
                    reply = await assistant.handle_text(text)
                    await socket.send_text(json.dumps({"type": "reply", "content": reply}))
                except Exception as exc:
                    await socket.send_text(
                        json.dumps({"type": "error", "message": str(exc)})
                    )
                await socket.send_text(json.dumps({"type": "status", "state": "idle"}))
        except WebSocketDisconnect:
            return
        finally:
            assistant.events.off("agent.tool_call", forward)
            assistant.events.off("agent.tool_result", forward)

    return app


_INDEX_HTML = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8"/>
<meta name="viewport" content="width=device-width, initial-scale=1"/>
<title>__NAME__</title>
<link rel="icon" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg'
  viewBox='0 0 32 32'%3E%3Crect width='32' height='32' rx='8' fill='%23c2571b'/%3E
  %3Ctext x='16' y='22' font-size='15' font-family='sans-serif' font-weight='bold'
  fill='white' text-anchor='middle'%3EPy%3C/text%3E%3C/svg%3E"/>
<style>
  :root {
    --bg: #f6f4ef; --panel: #ffffff; --panel-2: #efece4; --border: #e0dbd0;
    --text: #1f2430; --muted: #6f6a5e; --accent: #c2571b; --accent-soft: #f3e2d5;
    --user-bubble: #1f2430; --user-text: #f6f4ef; --ok: #2f7d4f; --err: #b3372f;
    --shadow: 0 8px 30px rgba(31, 36, 48, .08); --radius: 14px;
  }
  [data-theme="dark"] {
    --bg: #14161d; --panel: #1c1f29; --panel-2: #232733; --border: #2f3442;
    --text: #e8e6df; --muted: #9a97a3; --accent: #e8804a; --accent-soft: #38281e;
    --user-bubble: #e8e6df; --user-text: #14161d;
    --shadow: 0 8px 30px rgba(0, 0, 0, .35);
  }
  * { box-sizing: border-box; margin: 0; padding: 0; }
  html, body { height: 100%; }
  body {
    font: 15px/1.55 "Georgia", "Iowan Old Style", serif;
    background: var(--bg); color: var(--text);
    display: flex; transition: background .25s, color .25s;
  }
  button { font: inherit; cursor: pointer; }

  /* ---------- sidebar ---------- */
  aside {
    width: 280px; min-width: 280px; height: 100vh; overflow-y: auto;
    background: var(--panel-2); border-right: 1px solid var(--border);
    padding: 22px 18px; display: flex; flex-direction: column; gap: 18px;
  }
  .brand { display: flex; align-items: center; gap: 10px; }
  .brand .dot {
    width: 34px; height: 34px; border-radius: 10px; flex: none;
    background: linear-gradient(135deg, var(--accent), #8a3d12);
    display: grid; place-items: center; color: #fff; font-weight: 700;
    font-family: ui-sans-serif, system-ui; font-size: 15px;
  }
  .brand h1 { font-size: 19px; letter-spacing: .5px; }
  .brand small { display: block; color: var(--muted); font-size: 11.5px; font-style: italic; }
  .card {
    background: var(--panel); border: 1px solid var(--border);
    border-radius: var(--radius); padding: 13px 14px;
  }
  .card h2 {
    font-size: 11px; text-transform: uppercase; letter-spacing: .12em;
    color: var(--muted); margin-bottom: 9px; font-family: ui-sans-serif, system-ui;
  }
  .kv { display: flex; justify-content: space-between; font-size: 13px; padding: 2.5px 0; }
  .kv b { font-weight: 600; }
  .model-name {
    max-width: 140px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
  }
  .pill {
    display: inline-block; margin: 2.5px 3px 2.5px 0; padding: 3px 9px;
    border: 1px solid var(--border); border-radius: 999px;
    font-size: 12px; background: var(--panel-2);
  }
  .agent-badge {
    display: inline-flex; align-items: center; gap: 6px; font-size: 12.5px;
    color: var(--ok); font-family: ui-sans-serif, system-ui;
  }
  .agent-badge::before { content: ""; width: 7px; height: 7px; border-radius: 50%;
    background: var(--ok); box-shadow: 0 0 0 3px color-mix(in srgb, var(--ok) 25%, transparent); }
  .sidebar-footer { margin-top: auto; display: flex; gap: 8px; }
  .ghost-btn {
    flex: 1; padding: 8px 10px; border-radius: 10px; border: 1px solid var(--border);
    background: var(--panel); color: var(--text); font-size: 13px;
    font-family: ui-sans-serif, system-ui;
  }
  .ghost-btn:hover { border-color: var(--accent); color: var(--accent); }

  /* ---------- main ---------- */
  main { flex: 1; height: 100vh; display: flex; flex-direction: column; min-width: 0; }
  #log {
    flex: 1; overflow-y: auto; padding: 34px clamp(16px, 6vw, 90px) 10px;
    display: flex; flex-direction: column; gap: 16px; scroll-behavior: smooth;
  }
  .msg { max-width: 72ch; animation: rise .22s ease both; }
  @keyframes rise { from { opacity: 0; transform: translateY(8px); } }
  .msg .who {
    font-size: 11px; text-transform: uppercase; letter-spacing: .12em;
    color: var(--muted); margin-bottom: 5px; font-family: ui-sans-serif, system-ui;
  }
  .bubble {
    padding: 12px 16px; border-radius: var(--radius); box-shadow: var(--shadow);
    white-space: pre-wrap; word-wrap: break-word;
  }
  .msg.user { align-self: flex-end; text-align: right; }
  .msg.user .bubble {
    background: var(--user-bubble); color: var(--user-text);
    border-bottom-right-radius: 4px; text-align: left;
  }
  .msg.assistant .bubble {
    background: var(--panel); border: 1px solid var(--border);
    border-bottom-left-radius: 4px;
  }
  .bubble code {
    font-family: ui-monospace, "SF Mono", Menlo, monospace; font-size: 13px;
    background: var(--panel-2); padding: 1.5px 5px; border-radius: 5px;
  }
  .bubble strong { font-weight: 700; }
  .bubble em { font-style: italic; }

  /* tool activity trace */
  .trace {
    align-self: flex-start; max-width: 72ch; width: 100%;
    border-left: 3px solid var(--accent); padding-left: 12px;
    font-family: ui-sans-serif, system-ui;
  }
  .trace .step {
    display: flex; align-items: baseline; gap: 8px; padding: 3px 0;
    font-size: 12.5px; color: var(--muted); animation: rise .2s ease both;
  }
  .trace .tool-name {
    color: var(--accent); font-weight: 600; background: var(--accent-soft);
    border-radius: 6px; padding: 1px 7px;
  }
  .trace .result-ok::before { content: "✓ "; color: var(--ok); }
  .trace .result-err::before { content: "✕ "; color: var(--err); }
  .trace .args { opacity: .8; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }

  /* typing indicator */
  .typing { display: inline-flex; gap: 5px; padding: 14px 18px; }
  .typing i {
    width: 7px; height: 7px; border-radius: 50%; background: var(--muted);
    animation: blink 1.2s infinite;
  }
  .typing i:nth-child(2) { animation-delay: .18s; }
  .typing i:nth-child(3) { animation-delay: .36s; }
  @keyframes blink { 0%, 70%, 100% { opacity: .25; } 35% { opacity: 1; } }

  /* suggestions + composer */
  #suggest {
    display: flex; gap: 8px; flex-wrap: wrap;
    padding: 8px clamp(16px, 6vw, 90px);
  }
  .chip {
    border: 1px solid var(--border); background: var(--panel); color: var(--muted);
    padding: 6px 13px; border-radius: 999px; font-size: 13px;
    font-family: ui-sans-serif, system-ui; transition: all .15s;
  }
  .chip:hover { color: var(--accent); border-color: var(--accent); transform: translateY(-1px); }
  #composer {
    display: flex; gap: 10px; align-items: flex-end;
    padding: 12px clamp(16px, 6vw, 90px) 22px;
  }
  #input {
    flex: 1; resize: none; max-height: 140px; padding: 13px 16px;
    background: var(--panel); color: var(--text);
    border: 1px solid var(--border); border-radius: var(--radius);
    font: inherit; outline: none; box-shadow: var(--shadow);
  }
  #input:focus { border-color: var(--accent); }
  #send {
    height: 48px; width: 48px; border-radius: 12px; border: none; flex: none;
    background: var(--accent); color: #fff; font-size: 19px;
    display: grid; place-items: center; transition: transform .12s, opacity .2s;
  }
  #send:hover { transform: translateY(-1px); }
  #send:disabled { opacity: .45; transform: none; cursor: default; }
  .icon-btn {
    height: 48px; width: 48px; border-radius: 12px; flex: none; font-size: 18px;
    border: 1px solid var(--border); background: var(--panel); color: var(--text);
    display: grid; place-items: center; transition: all .15s;
  }
  .icon-btn:hover { border-color: var(--accent); }
  .icon-btn.rec {
    border-color: var(--err); color: var(--err);
    animation: pulse 1.1s infinite;
  }
  @keyframes pulse {
    0%, 100% { box-shadow: 0 0 0 0 color-mix(in srgb, var(--err) 40%, transparent); }
    55% { box-shadow: 0 0 0 8px transparent; }
  }
  #conn {
    text-align: center; font-size: 11.5px; color: var(--muted); padding-bottom: 8px;
    font-family: ui-sans-serif, system-ui;
  }

  /* ---------- architecture modal ---------- */
  #arch-modal { position: fixed; inset: 0; z-index: 40; display: grid; place-items: center; }
  #arch-modal[hidden] { display: none; }
  .arch-backdrop {
    position: absolute; inset: 0; background: rgba(15, 17, 22, .55);
    backdrop-filter: blur(3px);
  }
  .arch-panel {
    position: relative; width: min(680px, 92vw); max-height: 88vh; overflow-y: auto;
    background: var(--panel); border: 1px solid var(--border);
    border-radius: 18px; box-shadow: var(--shadow); padding: 22px 26px 26px;
    animation: rise .22s ease both;
  }
  .arch-panel header {
    display: flex; align-items: center; justify-content: space-between; margin-bottom: 16px;
  }
  .arch-panel h2 { font-size: 19px; }
  #arch-close {
    border: 1px solid var(--border); background: var(--panel-2); color: var(--muted);
    width: 32px; height: 32px; border-radius: 9px; font-size: 14px;
  }
  #arch-close:hover { color: var(--accent); border-color: var(--accent); }
  .flow { display: flex; flex-direction: column; align-items: stretch; gap: 2px; }
  .flow .node {
    background: var(--panel-2); border: 1px solid var(--border); border-radius: 12px;
    padding: 12px 16px; display: flex; flex-direction: column; gap: 4px;
  }
  .flow .node b { font-size: 14.5px; }
  .flow .node span {
    font-size: 12.5px; color: var(--muted); font-family: ui-sans-serif, system-ui;
  }
  .flow .node.accent { border-color: var(--accent); background: var(--accent-soft); }
  .flow .node.accent .hint { color: var(--accent); }
  .flow .arrow {
    text-align: center; color: var(--muted); font-size: 11px; padding: 2px 0;
  }
  .tool-cols { display: grid; grid-template-columns: 1fr 1fr; gap: 12px; margin-top: 6px; }
  .tool-cols h3 {
    font-size: 10.5px; text-transform: uppercase; letter-spacing: .12em;
    color: var(--muted); margin-bottom: 6px; font-family: ui-sans-serif, system-ui;
  }
  .pill.dim { opacity: .55; }
  @media (max-width: 520px) { .tool-cols { grid-template-columns: 1fr; } }

  @media (max-width: 760px) { aside { display: none; } }
</style>
</head>
<body>
<aside>
  <div class="brand">
    <div class="dot">Py</div>
    <div><h1>__NAME__</h1><small>your agentic assistant</small></div>
  </div>
  <div class="card">
    <h2>Agent</h2>
    <div id="agent-state" class="agent-badge">connecting…</div>
    <div class="kv"><span>LLM</span><b id="llm">—</b></div>
    <div class="kv"><span>Model</span><b id="model" class="model-name">—</b></div>
    <div class="kv"><span>Voice</span><b id="tts">—</b></div>
  </div>
  <div class="card">
    <h2>Skills</h2>
    <div id="skills"><span class="pill">loading…</span></div>
  </div>
  <div class="card" id="mcp-card" hidden>
    <h2>MCP Tools</h2>
    <div id="mcp-tools"></div>
  </div>
  <div class="sidebar-footer">
    <button class="ghost-btn" id="arch-open">🗺 Architecture</button>
    <button class="ghost-btn" id="clear">Clear chat</button>
    <button class="ghost-btn" id="speak-toggle">🔇 Speak</button>
    <button class="ghost-btn" id="theme">◐ Theme</button>
  </div>
</aside>

<div id="arch-modal" hidden>
  <div class="arch-backdrop" id="arch-backdrop"></div>
  <div class="arch-panel">
    <header>
      <h2>How __NAME__ works</h2>
      <button id="arch-close" title="Close">✕</button>
    </header>
    <div class="flow">
      <div class="node">
        <b>Browser UI</b>
        <span>chat · voice input · spoken replies · live activity trace — over WebSocket</span>
      </div>
      <div class="arrow">▼</div>
      <div class="node">
        <b>Assistant orchestrator</b>
        <span>conversation memory (7-item window + SQLite) · event bus · plugin registry</span>
      </div>
      <div class="arrow">▼</div>
      <div class="node accent">
        <b id="arch-loop">Agent loop</b>
        <span id="arch-llm">LLM: —</span>
        <span class="hint" id="arch-hint">plans → calls tools → reads results → answers</span>
      </div>
      <div class="arrow">▼</div>
      <div class="node">
        <b>Tools</b>
        <div class="tool-cols">
          <div><h3>Skills</h3><div id="arch-skills"><span class="pill">—</span></div></div>
          <div><h3>MCP servers</h3>
            <div id="arch-mcp"><span class="pill dim">none connected</span></div></div>
        </div>
      </div>
      <div class="arrow">▼</div>
      <div class="node">
        <b>Reply</b>
        <span>one synthesized answer → chat bubble · optional speech (TTS)</span>
      </div>
    </div>
  </div>
</div>

<main>
  <div id="log"></div>
  <div id="suggest"></div>
  <form id="composer">
    <textarea id="input" rows="1" placeholder="Ask __NAME__ anything…"
      autocomplete="off"></textarea>
    <button type="button" id="mic" class="icon-btn" title="Voice input">🎙</button>
    <button id="send" title="Send">➤</button>
  </form>
  <div id="conn">connecting…</div>
</main>

<script>
(() => {
  const $ = (id) => document.getElementById(id);
  const log = $('log'), input = $('input'), send = $('send'), conn = $('conn');
  let ws, trace = null, typingEl = null, busy = false;

  /* ---------- theme ---------- */
  const applyTheme = (t) => document.documentElement.setAttribute('data-theme', t);
  const savedTheme = localStorage.getItem('pysha-theme') ||
    (matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light');
  applyTheme(savedTheme);
  $('theme').onclick = () => {
    const next = document.documentElement.getAttribute('data-theme') === 'dark' ? 'light' : 'dark';
    applyTheme(next); localStorage.setItem('pysha-theme', next);
  };

  /* ---------- tiny markdown (bold / italic / inline code) ---------- */
  const esc = (s) => s.replace(/[&<>]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;'}[c]));
  const md = (s) => esc(s)
    .replace(/`([^`]+)`/g, '<code>$1</code>')
    .replace(/\\*\\*([^*]+)\\*\\*/g, '<strong>$1</strong>')
    .replace(/(^|\\s)\\*([^*\\n]+)\\*/g, '$1<em>$2</em>');

  /* ---------- rendering ---------- */
  const scroll = () => { log.scrollTop = log.scrollHeight; };
  function addMsg(role, text) {
    const wrap = document.createElement('div');
    wrap.className = 'msg ' + role;
    wrap.innerHTML = '<div class="who">' + (role === 'user' ? 'you' : '__NAME__') + '</div>';
    const bubble = document.createElement('div');
    bubble.className = 'bubble';
    bubble.innerHTML = md(text);
    wrap.appendChild(bubble);
    log.appendChild(wrap); scroll();
    return wrap;
  }
  function showTyping() {
    hideTyping();
    typingEl = document.createElement('div');
    typingEl.className = 'msg assistant';
    typingEl.innerHTML = '<div class="who">__NAME__</div>' +
      '<div class="bubble typing"><i></i><i></i><i></i></div>';
    log.appendChild(typingEl); scroll();
  }
  function hideTyping() { if (typingEl) { typingEl.remove(); typingEl = null; } }
  function ensureTrace() {
    if (!trace) {
      trace = document.createElement('div');
      trace.className = 'trace';
      log.insertBefore(trace, typingEl); scroll();
    }
    return trace;
  }
  function addStep(html) {
    const el = document.createElement('div');
    el.className = 'step'; el.innerHTML = html;
    ensureTrace().appendChild(el); scroll();
  }

  /* ---------- websocket ---------- */
  function connect() {
    const proto = location.protocol === 'https:' ? 'wss://' : 'ws://';
    ws = new WebSocket(proto + location.host + '/ws');
    ws.onopen = () => { conn.textContent = 'connected'; setBusy(false); };
    ws.onclose = () => {
      conn.textContent = 'disconnected — retrying…';
      setBusy(true); setTimeout(connect, 1500);
    };
    ws.onmessage = (e) => {
      let m; try { m = JSON.parse(e.data); } catch { return; }
      if (m.type === 'tool_call') {
        addStep('using <span class="tool-name">' + esc(m.name) + '</span>' +
          '<span class="args">' + esc(JSON.stringify(m.arguments || {})) + '</span>');
      } else if (m.type === 'tool_result') {
        const cls = m.is_error ? 'result-err' : 'result-ok';
        const text = (m.result || '').slice(0, 160);
        addStep('<span class="' + cls + '"></span><span class="args">' + esc(text) + '</span>');
      } else if (m.type === 'reply') {
        hideTyping(); trace = null;
        addMsg('assistant', m.content);
        maybeSpeak(m.content);
        setBusy(false);
      } else if (m.type === 'error') {
        hideTyping(); trace = null;
        addMsg('assistant', '⚠️ ' + m.message);
        setBusy(false);
      }
    };
  }
  connect();

  /* ---------- sending ---------- */
  function setBusy(b) { busy = b; send.disabled = b; }
  function submit() {
    const text = input.value.trim();
    if (!text || busy || !ws || ws.readyState !== 1) return;
    addMsg('user', text);
    input.value = ''; input.style.height = 'auto';
    setBusy(true); showTyping();
    ws.send(JSON.stringify({ type: 'chat', text }));
  }
  $('composer').addEventListener('submit', (e) => { e.preventDefault(); submit(); });
  input.addEventListener('keydown', (e) => {
    if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); submit(); }
  });
  input.addEventListener('input', () => {
    input.style.height = 'auto';
    input.style.height = Math.min(input.scrollHeight, 140) + 'px';
  });
  $('clear').onclick = () => { log.innerHTML = ''; };

  /* ---------- architecture modal ---------- */
  const archModal = $('arch-modal');
  const archToggle = (show) => { archModal.hidden = !show; };
  $('arch-open').onclick = () => archToggle(true);
  $('arch-close').onclick = () => archToggle(false);
  $('arch-backdrop').onclick = () => archToggle(false);
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape' && !archModal.hidden) archToggle(false);
  });
  function fillPills(el, names, emptyText) {
    el.innerHTML = '';
    if (!names.length) {
      const p = document.createElement('span');
      p.className = 'pill dim'; p.textContent = emptyText;
      el.appendChild(p); return;
    }
    for (const n of names) {
      const p = document.createElement('span');
      p.className = 'pill'; p.textContent = n;
      el.appendChild(p);
    }
  }
  function renderArch(s) {
    const llm = (s.engines && s.engines.llm) || null;
    $('arch-loop').textContent = s.agent_mode ? 'Agent loop' : 'Classic routing';
    $('arch-hint').textContent = s.agent_mode
      ? 'plans → calls tools → reads results → answers (multi-step)'
      : 'regex fast-path picks one skill; unmatched input goes to the LLM';
    $('arch-llm').textContent = llm
      ? 'LLM: ' + llm + (s.model ? ' · ' + s.model : '')
      : 'no LLM configured — skill fast-path only';
    fillPills($('arch-skills'), (s.skills || []).map(x => x.name), 'none');
    fillPills($('arch-mcp'), (s.mcp_tools || []).map(x => x.name), 'none connected');
  }

  /* ---------- spoken replies (browser speech synthesis) ---------- */
  let speakOn = localStorage.getItem('pysha-speak') === '1';
  const speakBtn = $('speak-toggle');
  const renderSpeakBtn = () => { speakBtn.textContent = (speakOn ? '🔊' : '🔇') + ' Speak'; };
  renderSpeakBtn();
  speakBtn.onclick = () => {
    speakOn = !speakOn;
    localStorage.setItem('pysha-speak', speakOn ? '1' : '0');
    if (!speakOn) speechSynthesis.cancel();
    renderSpeakBtn();
  };
  function maybeSpeak(text) {
    if (!speakOn || !('speechSynthesis' in window)) return;
    speechSynthesis.cancel();
    speechSynthesis.speak(new SpeechSynthesisUtterance(text.replace(/[*`_#]/g, '')));
  }

  /* ---------- voice input (browser speech recognition) ---------- */
  const mic = $('mic');
  const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
  if (!SR) {
    mic.hidden = true;
  } else {
    const rec = new SR();
    rec.lang = navigator.language || 'en-US';
    rec.interimResults = true;
    let listening = false;
    rec.onresult = (e) => {
      let text = '';
      for (const r of e.results) text += r[0].transcript;
      input.value = text;
      if (e.results[e.results.length - 1].isFinal) { rec.stop(); submit(); }
    };
    rec.onend = () => { listening = false; mic.classList.remove('rec'); };
    rec.onerror = () => { listening = false; mic.classList.remove('rec'); };
    mic.onclick = () => {
      if (listening) { rec.stop(); return; }
      listening = true; mic.classList.add('rec');
      try { rec.start(); } catch { listening = false; mic.classList.remove('rec'); }
    };
  }

  /* ---------- restore chat history ---------- */
  fetch('/api/history?limit=50').then(r => r.json()).then((rows) => {
    if (!Array.isArray(rows) || !rows.length || log.children.length) return;
    for (const row of rows) {
      if (row.role === 'user' || row.role === 'assistant') addMsg(row.role, row.content);
    }
  }).catch(() => {});

  /* ---------- suggestions ---------- */
  const suggestions = [
    'Weather in Tokyo', "What's 12% of 1,840?", 'Remember that my wifi password is hunter2',
    'What time is it?', 'Latest tech headlines',
  ];
  const suggest = $('suggest');
  for (const s of suggestions) {
    const chip = document.createElement('button');
    chip.type = 'button'; chip.className = 'chip'; chip.textContent = s;
    chip.onclick = () => { input.value = s; submit(); };
    suggest.appendChild(chip);
  }

  /* ---------- status sidebar ---------- */
  fetch('/api/status').then(r => r.json()).then((s) => {
    $('llm').textContent = (s.engines && s.engines.llm) || '—';
    $('model').textContent = s.model || '—';
    $('tts').textContent = (s.engines && s.engines.tts) || '—';
    const badge = $('agent-state');
    badge.textContent = s.agent_mode ? 'agent mode · tools enabled' : 'classic mode';
    if (!s.agent_mode) badge.style.color = 'var(--muted)';
    const box = $('skills'); box.innerHTML = '';
    (s.skills || []).forEach((sk) => {
      const p = document.createElement('span');
      p.className = 'pill'; p.textContent = sk.name; p.title = sk.description;
      box.appendChild(p);
    });
    const mcpTools = s.mcp_tools || [];
    if (mcpTools.length) {
      $('mcp-card').hidden = false;
      const mbox = $('mcp-tools');
      mcpTools.forEach((t) => {
        const p = document.createElement('span');
        p.className = 'pill'; p.textContent = t.name; p.title = t.description;
        mbox.appendChild(p);
      });
    }
    renderArch(s);
  }).catch(() => {});
})();
</script>
</body>
</html>
"""
