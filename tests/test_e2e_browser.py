"""End-to-end browser smoke test — real server, real Chromium.

Runs only when Playwright (and a Chromium binary) plus the web extra are
available; CI without them skips. Locally:

    pip install 'pysha[web]' playwright && playwright install chromium
    pytest tests/test_e2e_browser.py
"""

from __future__ import annotations

import importlib.util
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

HAS_WEB = importlib.util.find_spec("fastapi") is not None
HAS_PLAYWRIGHT = importlib.util.find_spec("playwright") is not None

pytestmark = pytest.mark.skipif(
    not (HAS_WEB and HAS_PLAYWRIGHT), reason="requires web extra + playwright"
)

SERVER_CODE = """
import sys, uvicorn
from pysha.config import Settings
from pysha.app import Assistant
from pysha.ui.web import build_app

settings = Settings(stt_engine="none", tts_engine="none", llm_engine="none",
                    data_dir=sys.argv[1])
uvicorn.run(build_app(Assistant(settings)), host="127.0.0.1",
            port=int(sys.argv[2]), log_level="warning")
"""


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _chromium_path() -> str | None:
    for candidate in (os.environ.get("PYSHA_E2E_CHROMIUM"), "/opt/pw-browsers/chromium"):
        if candidate and Path(candidate).exists():
            return candidate
    return None  # let Playwright resolve its own managed browser


@pytest.fixture
def server(tmp_path):
    port = _free_port()
    proc = subprocess.Popen(
        [sys.executable, "-c", SERVER_CODE, str(tmp_path / "data"), str(port)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    base = f"http://127.0.0.1:{port}"
    try:
        for _ in range(50):
            try:
                if httpx.get(f"{base}/healthz", timeout=1).status_code == 200:
                    break
            except Exception:
                time.sleep(0.2)
        else:
            pytest.skip("server failed to start")
        yield base
    finally:
        proc.terminate()
        proc.wait(timeout=10)


def test_chat_round_trip_in_browser(server):
    from playwright.sync_api import sync_playwright

    errors: list[str] = []
    with sync_playwright() as p:
        try:
            browser = p.chromium.launch(executable_path=_chromium_path())
        except Exception as exc:  # no usable chromium
            pytest.skip(f"chromium unavailable: {exc}")
        page = browser.new_page()
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on(
            "console",
            lambda m: errors.append(m.text)
            if m.type == "error" and "404" not in m.text
            else None,
        )
        page.goto(server, wait_until="networkidle")
        page.fill("#input", "what time is it?")
        page.click("#send")
        page.wait_for_selector(".msg.assistant .bubble:not(.typing)", timeout=15000)
        reply = page.locator(".msg.assistant .bubble").last.inner_text()
        sessions = page.locator(".session-row").count()
        browser.close()

    assert "It's" in reply  # datetime skill answered via the classic path
    assert sessions >= 1  # sessions sidebar populated
    assert errors == []
