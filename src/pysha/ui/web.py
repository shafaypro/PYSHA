"""FastAPI web interface — REST + WebSocket chat with live agent activity.

The single-page UI streams structured frames over the WebSocket:

- ``{"type": "status", "state": "thinking" | "idle"}``
- ``{"type": "delta", "text"}`` — streamed reply tokens
- ``{"type": "tool_call", "name", "arguments"}`` — agent picked a tool
- ``{"type": "tool_result", "name", "result", "is_error"}``
- ``{"type": "reply", "content"}`` — final assistant answer
- ``{"type": "cancelled"}`` — the user stopped the running turn
- ``{"type": "reminder", "text"}`` — a scheduled reminder came due
- ``{"type": "error", "message"}``

Client → server frames: ``{"type": "chat", "text"}`` and ``{"type": "cancel"}``.

Set ``PYSHA_WEB_TOKEN`` to require a bearer token (``Authorization`` header or
``?token=`` query parameter) on every request — pages, API, and WebSocket.

Install with: ``pip install 'pysha[web]'``
Run via: ``pysha web``
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import secrets
import time
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from pysha.app import Assistant
    from pysha.core.events import Event

# Imported at module level (guarded) so FastAPI can resolve endpoint
# annotations like ``WebSocket`` under ``from __future__ import annotations``.
try:  # pragma: no cover - exercised via build_app
    from fastapi import (
        FastAPI,
        HTTPException,
        Query,
        Request,
        WebSocket,
        WebSocketDisconnect,
    )
    from fastapi.responses import HTMLResponse, PlainTextResponse
    from pydantic import BaseModel

    class ChatRequest(BaseModel):
        message: str

    class ChatResponse(BaseModel):
        reply: str

    class RenameRequest(BaseModel):
        title: str

except ImportError:  # pragma: no cover
    FastAPI = None  # type: ignore[assignment,misc]


class TokenBucket:
    """Simple token-bucket rate limiter: *rate* tokens per minute, burstable."""

    def __init__(self, rate_per_minute: int) -> None:
        self._rate = rate_per_minute / 60.0
        self._capacity = float(rate_per_minute)
        self._tokens = float(rate_per_minute)
        self._last = time.monotonic()

    def allow(self) -> bool:
        now = time.monotonic()
        self._tokens = min(self._capacity, self._tokens + (now - self._last) * self._rate)
        self._last = now
        if self._tokens >= 1.0:
            self._tokens -= 1.0
            return True
        return False


def build_app(assistant: Assistant) -> Any:
    """Construct a FastAPI application bound to *assistant*."""
    if FastAPI is None:  # pragma: no cover
        raise RuntimeError("Install the web extra: pip install 'pysha[web]'")

    app = FastAPI(title=f"{assistant.settings.assistant_name} API", version="2.3.0")
    started_at = time.monotonic()
    metrics: dict[str, int] = {
        "requests_total": 0,
        "tool_calls_total": 0,
        "tool_errors_total": 0,
        "reminders_fired_total": 0,
        "cancelled_total": 0,
    }

    # ----------------------------------------------------------------- auth

    token = assistant.settings.web_token

    def _token_ok(provided: str | None) -> bool:
        return not token or (provided is not None and secrets.compare_digest(provided, token))

    def _extract_token(request: Request) -> str | None:
        header = request.headers.get("authorization", "")
        if header.lower().startswith("bearer "):
            return header[7:]
        return request.query_params.get("token")

    rate_limit = assistant.settings.web_rate_limit
    buckets: dict[str, TokenBucket] = {}

    def _rate_ok(client_key: str) -> bool:
        if not rate_limit:
            return True
        bucket = buckets.get(client_key)
        if bucket is None:
            if len(buckets) > 10_000:  # cap memory under address churn
                buckets.clear()
            bucket = buckets[client_key] = TokenBucket(rate_limit)
        return bucket.allow()

    @app.middleware("http")
    async def _auth_middleware(request: Request, call_next: Any) -> Any:
        if request.url.path == "/healthz":
            return await call_next(request)
        if not _token_ok(_extract_token(request)):
            return PlainTextResponse("unauthorized", status_code=401)
        client = request.client.host if request.client else "unknown"
        if not _rate_ok(client):
            return PlainTextResponse("rate limit exceeded", status_code=429)
        return await call_next(request)

    # ----------------------------------------------------------------- metrics

    async def _count(event: Event) -> None:
        if event.name == "user.message":
            metrics["requests_total"] += 1
        elif event.name == "agent.tool_call":
            metrics["tool_calls_total"] += 1
        elif event.name == "agent.tool_result" and event.data.get("is_error"):
            metrics["tool_errors_total"] += 1
        elif event.name == "reminder.due":
            metrics["reminders_fired_total"] += 1

    for name in ("user.message", "agent.tool_call", "agent.tool_result", "reminder.due"):
        assistant.events.on(name, _count)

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

    @app.get("/metrics", response_class=PlainTextResponse)
    async def prometheus_metrics() -> str:
        lines = [f"pysha_uptime_seconds {time.monotonic() - started_at:.0f}"]
        lines += [f"pysha_{key} {value}" for key, value in metrics.items()]
        return "\n".join(lines) + "\n"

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

    # ----------------------------------------------------------------- sessions

    @app.get("/api/sessions")
    async def list_sessions() -> dict[str, Any]:
        return {
            "active": assistant.session_id,
            "sessions": await assistant.store.list_sessions(),
        }

    @app.post("/api/sessions")
    async def create_session() -> dict[str, str]:
        return {"id": await assistant.new_session()}

    @app.post("/api/sessions/{session_id}/activate")
    async def activate_session(session_id: str) -> dict[str, str]:
        known = {s["id"] for s in await assistant.store.list_sessions()}
        if session_id not in known:
            raise HTTPException(status_code=404, detail="unknown session")
        await assistant.switch_session(session_id)
        return {"id": session_id}

    @app.get("/api/sessions/{session_id}/export")
    async def export_session(
        session_id: str, export_format: str = Query("markdown", alias="format")
    ) -> Any:
        sessions = {s["id"]: s for s in await assistant.store.list_sessions()}
        if session_id not in sessions:
            raise HTTPException(status_code=404, detail="unknown session")
        title = sessions[session_id]["title"]
        rows = await assistant.store.load_session(session_id, limit=1000)
        if export_format == "json":
            return {"id": session_id, "title": title, "messages": rows}
        name = assistant.settings.assistant_name
        lines = [f"# {title}", ""]
        for row in rows:
            speaker = "You" if row["role"] == "user" else name
            lines += [f"**{speaker}** · {row['created_at']}", "", row["content"], ""]
        return PlainTextResponse(
            "\n".join(lines),
            media_type="text/markdown",
            headers={
                "Content-Disposition": f'attachment; filename="chat-{session_id[:8]}.md"'
            },
        )

    @app.patch("/api/sessions/{session_id}")
    async def rename_session(session_id: str, req: RenameRequest) -> dict[str, str]:
        await assistant.store.rename_session(session_id, req.title)
        return {"id": session_id, "title": req.title}

    @app.delete("/api/sessions/{session_id}")
    async def delete_session(session_id: str) -> dict[str, str]:
        await assistant.store.delete_session(session_id)
        if session_id == assistant.session_id:
            await assistant.new_session()
        return {"deleted": session_id, "active": assistant.session_id}

    @app.post("/chat", response_model=ChatResponse)
    async def chat(req: ChatRequest) -> ChatResponse:
        return ChatResponse(reply=await assistant.handle_text(req.message))

    @app.post("/api/transcribe")
    async def transcribe(request: Request) -> dict[str, Any]:
        """Server-side STT bridge: POST raw audio bytes, get a transcript.

        Used by browsers without the SpeechRecognition API (the mic button
        falls back to MediaRecorder + upload). Audio-format support depends on
        the configured STT engine — Whisper handles webm/opus natively.
        """
        if assistant.stt is None:
            raise HTTPException(status_code=503, detail="no STT engine configured")
        audio = await request.body()
        if not audio:
            raise HTTPException(status_code=400, detail="empty audio body")
        try:
            transcript = await assistant.stt.transcribe(
                audio, language=assistant.settings.stt_language
            )
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"transcription failed: {exc}") from exc
        return {"text": transcript.text, "confidence": transcript.confidence}

    @app.websocket("/ws")
    async def ws(socket: WebSocket) -> None:
        if not _token_ok(socket.query_params.get("token")):
            await socket.close(code=4401)
            return
        await socket.accept()

        async def send(frame: dict[str, Any]) -> None:
            with contextlib.suppress(Exception):
                await socket.send_text(json.dumps(frame, default=str))

        async def forward(event: Event) -> None:
            frame: dict[str, Any] = {"type": event.name.removeprefix("agent.")}
            if event.name == "reminder.due":
                frame["type"] = "reminder"
            frame.update(event.data)
            await send(frame)

        forwarded = ("agent.tool_call", "agent.tool_result", "agent.delta", "reminder.due")
        for name in forwarded:
            assistant.events.on(name, forward)

        current: asyncio.Task | None = None
        ws_bucket = TokenBucket(rate_limit) if rate_limit else None

        async def process(text: str) -> None:
            await send({"type": "status", "state": "thinking"})
            try:
                reply = await assistant.handle_text(text)
                await send({"type": "reply", "content": reply})
            except asyncio.CancelledError:
                metrics["cancelled_total"] += 1
                await send({"type": "cancelled"})
                raise
            except Exception as exc:
                await send({"type": "error", "message": str(exc)})
            finally:
                await send({"type": "status", "state": "idle"})

        try:
            while True:
                raw = await socket.receive_text()
                try:
                    payload = json.loads(raw)
                except json.JSONDecodeError:
                    payload = {"type": "chat", "text": raw}
                kind = payload.get("type", "chat")
                if kind == "cancel":
                    if current is not None and not current.done():
                        current.cancel()
                    continue
                text = str(payload.get("text", "")).strip()
                if not text:
                    continue
                if ws_bucket is not None and not ws_bucket.allow():
                    await send({"type": "error", "message": "Rate limit exceeded — slow down."})
                    continue
                if current is not None and not current.done():
                    continue  # one turn at a time per connection
                current = asyncio.create_task(process(text))
        except WebSocketDisconnect:
            return
        finally:
            if current is not None and not current.done():
                current.cancel()
            for name in forwarded:
                assistant.events.off(name, forward)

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

  /* ---------- sessions ---------- */
  .mini-btn {
    float: right; border: 1px solid var(--border); background: var(--panel-2);
    color: var(--muted); width: 22px; height: 22px; border-radius: 7px;
    font-size: 13px; line-height: 1;
  }
  .mini-btn:hover { color: var(--accent); border-color: var(--accent); }
  .session-row {
    display: flex; align-items: center; gap: 6px; padding: 6px 8px;
    border-radius: 8px; cursor: pointer; font-size: 13px;
    font-family: ui-sans-serif, system-ui;
  }
  .session-row:hover { background: var(--panel-2); }
  .session-row.active { background: var(--accent-soft); color: var(--accent); }
  .session-row .title {
    flex: 1; overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
  }
  .session-row .del { border: none; background: none; color: var(--muted); font-size: 12px; }
  .session-row .del:hover { color: var(--err); }

  /* ---------- toasts ---------- */
  #toasts {
    position: fixed; right: 18px; bottom: 18px; z-index: 60;
    display: flex; flex-direction: column; gap: 8px;
  }
  .toast {
    background: var(--panel); border: 1px solid var(--accent); color: var(--text);
    border-radius: 12px; padding: 12px 16px; box-shadow: var(--shadow);
    max-width: 320px; font-family: ui-sans-serif, system-ui; font-size: 13.5px;
    animation: rise .25s ease both;
  }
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
    <h2>Chats
      <button id="new-chat" class="mini-btn" title="New chat">＋</button>
      <button id="export-chat" class="mini-btn" title="Download this chat">⬇</button>
    </h2>
    <div id="session-list"><span class="pill dim">loading…</span></div>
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
<div id="toasts"></div>

<script>
(() => {
  const $ = (id) => document.getElementById(id);
  const log = $('log'), input = $('input'), send = $('send'), conn = $('conn');
  let ws, trace = null, typingEl = null, busy = false;
  let streamEl = null;  // in-progress streaming reply bubble

  /* ---------- auth token (PYSHA_WEB_TOKEN deployments) ---------- */
  const TOKEN = new URLSearchParams(location.search).get('token') || '';
  const withToken = (path) =>
    TOKEN ? path + (path.includes('?') ? '&' : '?') + 'token=' + encodeURIComponent(TOKEN) : path;
  const api = (path, opts) => fetch(withToken(path), opts);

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

  /* ---------- streaming reply bubble ---------- */
  function dropStream() {
    if (streamEl) { streamEl.remove(); streamEl = null; }
  }
  function appendDelta(text) {
    if (!streamEl) {
      hideTyping();
      streamEl = document.createElement('div');
      streamEl.className = 'msg assistant';
      streamEl.innerHTML = '<div class="who">__NAME__</div><div class="bubble"></div>';
      log.appendChild(streamEl);
    }
    streamEl.querySelector('.bubble').textContent += text;
    scroll();
  }

  /* ---------- toasts ---------- */
  function showToast(text) {
    const t = document.createElement('div');
    t.className = 'toast'; t.textContent = text;
    $('toasts').appendChild(t);
    setTimeout(() => t.remove(), 8000);
  }

  /* ---------- websocket ---------- */
  function connect() {
    const proto = location.protocol === 'https:' ? 'wss://' : 'ws://';
    ws = new WebSocket(withToken(proto + location.host + '/ws'));
    ws.onopen = () => { conn.textContent = 'connected'; setBusy(false); };
    ws.onclose = () => {
      conn.textContent = 'disconnected — retrying…';
      setBusy(true); setTimeout(connect, 1500);
    };
    ws.onmessage = (e) => {
      let m; try { m = JSON.parse(e.data); } catch { return; }
      if (m.type === 'delta') {
        appendDelta(m.text || '');
      } else if (m.type === 'tool_call') {
        dropStream(); showTyping();  // streamed text so far was tool preamble
        addStep('using <span class="tool-name">' + esc(m.name) + '</span>' +
          '<span class="args">' + esc(JSON.stringify(m.arguments || {})) + '</span>');
      } else if (m.type === 'tool_result') {
        const cls = m.is_error ? 'result-err' : 'result-ok';
        const text = (m.result || '').slice(0, 160);
        addStep('<span class="' + cls + '"></span><span class="args">' + esc(text) + '</span>');
      } else if (m.type === 'reply') {
        hideTyping(); dropStream(); trace = null;
        addMsg('assistant', m.content);
        maybeSpeak(m.content);
        setBusy(false);
        loadSessions();
      } else if (m.type === 'cancelled') {
        hideTyping(); dropStream(); trace = null;
        addMsg('assistant', '⏹ Stopped.');
        setBusy(false);
      } else if (m.type === 'reminder') {
        showToast('⏰ Reminder: ' + (m.text || ''));
        maybeSpeak('Reminder: ' + (m.text || ''));
      } else if (m.type === 'error') {
        hideTyping(); dropStream(); trace = null;
        addMsg('assistant', '⚠️ ' + m.message);
        setBusy(false);
      }
    };
  }
  connect();

  /* ---------- sending ---------- */
  function setBusy(b) {
    busy = b;
    send.textContent = b ? '◼' : '➤';
    send.title = b ? 'Stop' : 'Send';
  }
  function submit() {
    const text = input.value.trim();
    if (!text || busy || !ws || ws.readyState !== 1) return;
    addMsg('user', text);
    input.value = ''; input.style.height = 'auto';
    setBusy(true); showTyping();
    ws.send(JSON.stringify({ type: 'chat', text }));
  }
  $('composer').addEventListener('submit', (e) => {
    e.preventDefault();
    if (busy) { ws && ws.readyState === 1 && ws.send(JSON.stringify({ type: 'cancel' })); }
    else submit();
  });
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

  /* ---------- voice input ---------- */
  // Prefer the browser SpeechRecognition API; fall back to recording audio
  // and posting it to the server-side STT bridge (/api/transcribe).
  const mic = $('mic');
  const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
  if (SR) {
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
  } else if (navigator.mediaDevices && window.MediaRecorder) {
    let recorder = null;
    mic.onclick = async () => {
      if (recorder && recorder.state === 'recording') { recorder.stop(); return; }
      let stream;
      try { stream = await navigator.mediaDevices.getUserMedia({ audio: true }); }
      catch { showToast('🎙 Microphone unavailable.'); return; }
      const chunks = [];
      recorder = new MediaRecorder(stream);
      recorder.ondataavailable = (e) => { if (e.data.size) chunks.push(e.data); };
      recorder.onstop = async () => {
        mic.classList.remove('rec');
        stream.getTracks().forEach((t) => t.stop());
        const blob = new Blob(chunks, { type: recorder.mimeType || 'audio/webm' });
        try {
          const r = await api('/api/transcribe', { method: 'POST', body: blob });
          if (!r.ok) throw new Error(await r.text());
          const data = await r.json();
          if (data.text) { input.value = data.text; submit(); }
          else showToast('🎙 Nothing recognized — try again.');
        } catch (err) {
          showToast('🎙 Transcription failed: ' + err.message);
        }
      };
      recorder.start();
      mic.classList.add('rec');
    };
  } else {
    mic.hidden = true;
  }

  /* ---------- chat history ---------- */
  function loadHistory() {
    api('/api/history?limit=50').then(r => r.json()).then((rows) => {
      if (!Array.isArray(rows)) return;
      log.innerHTML = ''; trace = null; typingEl = null; streamEl = null;
      for (const row of rows) {
        if (row.role === 'user' || row.role === 'assistant') addMsg(row.role, row.content);
      }
    }).catch(() => {});
  }
  loadHistory();

  /* ---------- sessions ---------- */
  let activeSession = null;
  function loadSessions() {
    api('/api/sessions').then(r => r.json()).then((data) => {
      activeSession = data.active;
      const box = $('session-list'); box.innerHTML = '';
      for (const s of data.sessions || []) {
        const row = document.createElement('div');
        row.className = 'session-row' + (s.id === data.active ? ' active' : '');
        const title = document.createElement('span');
        title.className = 'title';
        title.textContent = s.title || 'New chat';
        title.title = (s.message_count || 0) + ' messages';
        const del = document.createElement('button');
        del.className = 'del'; del.textContent = '✕'; del.title = 'Delete chat';
        del.onclick = (e) => {
          e.stopPropagation();
          api('/api/sessions/' + s.id, { method: 'DELETE' })
            .then(() => { loadSessions(); if (s.id === data.active) loadHistory(); });
        };
        row.appendChild(title); row.appendChild(del);
        row.onclick = () => {
          if (s.id === data.active || busy) return;
          api('/api/sessions/' + s.id + '/activate', { method: 'POST' })
            .then(() => { loadHistory(); loadSessions(); });
        };
        box.appendChild(row);
      }
    }).catch(() => {});
  }
  loadSessions();
  $('new-chat').onclick = () => {
    if (busy) return;
    api('/api/sessions', { method: 'POST' })
      .then(() => { loadHistory(); loadSessions(); });
  };
  $('export-chat').onclick = () => {
    if (activeSession) window.open(withToken('/api/sessions/' + activeSession + '/export'));
  };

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
  api('/api/status').then(r => r.json()).then((s) => {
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
