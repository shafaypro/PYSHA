"""Web app tests — REST endpoints, sessions API, auth, metrics, WebSocket.

Skipped when the ``web`` extra (FastAPI) isn't installed.
"""

from __future__ import annotations

import importlib.util
from dataclasses import dataclass, field

import pytest

from pysha.app import Assistant
from pysha.config import Settings
from pysha.core.engine import LLMResponse, ToolCall

HAS_WEB = importlib.util.find_spec("fastapi") is not None
pytestmark = pytest.mark.skipif(not HAS_WEB, reason="web extra not installed")


@dataclass
class WsToolLLM:
    name: str = "ws-fake"
    supports_tools: bool = True
    script: list[LLMResponse] = field(default_factory=list)

    async def start(self) -> None: ...
    async def stop(self) -> None: ...

    async def chat(self, messages, *, temperature=0.7, max_tokens=1024):
        return LLMResponse(content="plain")

    async def stream_chat(self, messages, *, temperature=0.7, max_tokens=1024):
        yield "plain"

    async def chat_with_tools(self, messages, *, tools, temperature=0.7, max_tokens=1024):
        return self.script.pop(0)


def make_client(tmp_path, **settings_kwargs):
    from starlette.testclient import TestClient

    from pysha.ui.web import build_app

    settings = Settings(
        stt_engine="none", tts_engine="none", llm_engine="none",
        data_dir=tmp_path, **settings_kwargs,
    )
    assistant = Assistant(settings)
    return assistant, TestClient(build_app(assistant))


def test_status_history_metrics(tmp_path):
    _, client = make_client(tmp_path)
    with client:
        status = client.get("/api/status").json()
        assert status["name"] == "PYSHA"
        assert isinstance(status["skills"], list) and status["mcp_tools"] == []
        assert client.get("/api/history").status_code == 200
        metrics = client.get("/metrics").text
        assert "pysha_requests_total 0" in metrics


def test_sessions_crud(tmp_path):
    assistant, client = make_client(tmp_path)
    with client:
        first = client.get("/api/sessions").json()
        assert first["active"] == assistant.session_id
        created = client.post("/api/sessions").json()["id"]
        assert created == assistant.session_id != first["active"]

        client.patch(f"/api/sessions/{created}", json={"title": "renamed"})
        sessions = client.get("/api/sessions").json()["sessions"]
        assert any(s["id"] == created and s["title"] == "renamed" for s in sessions)

        old = first["active"]
        assert client.post(f"/api/sessions/{old}/activate").status_code == 200
        assert assistant.session_id == old
        assert client.post("/api/sessions/bogus/activate").status_code == 404

        deleted = client.delete(f"/api/sessions/{old}").json()
        assert deleted["deleted"] == old and assistant.session_id != old


def test_token_auth(tmp_path):
    _, client = make_client(tmp_path, web_token="sekrit")
    with client:
        assert client.get("/api/status").status_code == 401
        assert client.get("/").status_code == 401
        assert client.get("/healthz").status_code == 200  # liveness stays open
        assert client.get("/api/status?token=sekrit").status_code == 200
        ok = client.get("/api/status", headers={"Authorization": "Bearer sekrit"})
        assert ok.status_code == 200
        with pytest.raises(Exception), client.websocket_connect("/ws") as ws:  # noqa: B017
            ws.receive_text()


def test_session_export(tmp_path):
    assistant, client = make_client(tmp_path)
    with client:
        sid = assistant.session_id
        # seed a message via the REST endpoint
        client.post("/chat", json={"message": "what time is it?"})
        md = client.get(f"/api/sessions/{sid}/export")
        assert md.status_code == 200
        assert md.headers["content-type"].startswith("text/markdown")
        assert "**You**" in md.text and "what time is it?" in md.text
        data = client.get(f"/api/sessions/{sid}/export?format=json").json()
        assert data["id"] == sid and len(data["messages"]) >= 2
        assert client.get("/api/sessions/bogus/export").status_code == 404


def test_rate_limit_http(tmp_path):
    _, client = make_client(tmp_path, web_rate_limit=3)
    with client:
        codes = [client.get("/api/status").status_code for _ in range(5)]
        assert codes[:3] == [200, 200, 200]
        assert 429 in codes[3:]
        # /healthz is exempt (liveness probes must never be throttled)
        assert client.get("/healthz").status_code == 200


@dataclass
class FakeSTT:
    name: str = "fake-stt"
    received: bytes = b""

    async def start(self) -> None: ...
    async def stop(self) -> None: ...

    async def transcribe(self, audio_bytes, *, language="en"):
        from pysha.core.engine import Transcript

        self.received = audio_bytes
        return Transcript(text="hello from audio", language=language)

    async def stream(self, *, language="en"):
        from pysha.core.engine import Transcript

        yield Transcript(text="hello", language=language)


def test_transcribe_bridge(tmp_path):
    assistant, client = make_client(tmp_path)
    with client:
        # no STT engine configured
        assert client.post("/api/transcribe", content=b"xx").status_code == 503
        stt = FakeSTT()
        assistant.stt = stt
        assert client.post("/api/transcribe", content=b"").status_code == 400
        ok = client.post("/api/transcribe", content=b"fake-audio-bytes")
        assert ok.status_code == 200
        assert ok.json()["text"] == "hello from audio"
        assert stt.received == b"fake-audio-bytes"


def test_websocket_agent_flow(tmp_path):
    assistant, client = make_client(tmp_path)
    with client:
        assistant.llm = WsToolLLM(
            script=[
                LLMResponse(
                    content="",
                    tool_calls=[
                        ToolCall(id="t1", name="calculator", arguments={"expression": "6*7"})
                    ],
                ),
                LLMResponse(content="It's 42."),
            ]
        )
        with client.websocket_connect("/ws") as ws:
            ws.send_text('{"type": "chat", "text": "what is 6*7?"}')
            frames = [ws.receive_json() for _ in range(5)]
        kinds = [f["type"] for f in frames]
        assert kinds == ["status", "tool_call", "tool_result", "reply", "status"]
        assert frames[3]["content"] == "It's 42."
        metrics = client.get("/metrics").text
        assert "pysha_requests_total 1" in metrics
        assert "pysha_tool_calls_total 1" in metrics
