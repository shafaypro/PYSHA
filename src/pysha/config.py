"""Pydantic-based configuration.

All settings can be supplied via environment variables (prefixed ``PYSHA_``)
or a ``.env`` file in the project root.  See ``.env.example`` for a template.
"""

from __future__ import annotations

from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Central configuration — immutable after load."""

    model_config = SettingsConfigDict(
        env_prefix="PYSHA_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # --- Engine selection ---
    stt_engine: str = Field(default="google", description="Name of the STT plugin to use.")
    tts_engine: str = Field(default="edge", description="Name of the TTS plugin to use.")
    llm_engine: str = Field(default="anthropic", description="Name of the LLM plugin to use.")

    # --- LLM keys / endpoints ---
    anthropic_api_key: str | None = None
    openai_api_key: str | None = None
    ollama_base_url: str = "http://localhost:11434"

    # --- LLM models ---
    anthropic_model: str = "claude-opus-4-8"
    openai_model: str = "gpt-4o"
    ollama_model: str = "llama3.1"

    # --- Semantic memory (embeddings) ---
    embedding_engine: str = Field(
        default="",
        description="Embedding plugin for semantic memory: openai | ollama | <custom>. "
        "Empty (default) = lexical BM25 search only.",
    )
    openai_embedding_model: str = "text-embedding-3-small"
    ollama_embedding_model: str = "nomic-embed-text"

    # --- Agent mode ---
    agent_mode: bool = Field(
        default=True,
        description="Let the LLM plan and call skills as tools (multi-step reasoning). "
        "Falls back to regex routing when the LLM lacks tool support.",
    )
    agent_max_iterations: int = Field(
        default=8, description="Maximum LLM<->tool round-trips per request."
    )
    agent_max_tokens: int = Field(
        default=1024, description="Max output tokens per agent LLM call."
    )
    agent_stream: bool = Field(
        default=True, description="Stream reply tokens live (agent.delta events) when supported."
    )
    tool_timeout: float = Field(
        default=30.0, description="Seconds before a single tool/skill call is aborted."
    )

    # --- MCP (Model Context Protocol) tool servers ---
    mcp_servers: str = Field(
        default="",
        description="JSON array of MCP servers, e.g. "
        '[{"name": "fs", "command": "npx", "args": [...]}, {"name": "r", "url": "https://..."}]. '
        "Requires: pip install 'pysha[mcp]'.",
    )

    # --- Speech ---
    stt_language: str = "en-US"
    tts_voice: str = "en-US-AriaNeural"
    tts_rate: str = "+0%"

    # --- Skill keys ---
    wolfram_app_id: str | None = None
    deepgram_api_key: str | None = None

    # --- Web UI ---
    web_host: str = "127.0.0.1"
    web_port: int = 8000
    web_token: str | None = Field(
        default=None,
        description="Optional bearer token. When set, every web request "
        "(pages, API, WebSocket) must carry it — use for non-localhost deployments.",
    )
    web_rate_limit: int = Field(
        default=0,
        description="Max requests per minute per client (HTTP) and messages per "
        "minute per WebSocket connection. 0 disables limiting (default). "
        "Recommended alongside PYSHA_WEB_TOKEN for non-localhost deployments.",
    )

    # --- General ---
    log_level: str = "INFO"
    assistant_name: str = "PYSHA"
    data_dir: Path = Field(default=Path("~/.pysha"))

    @property
    def resolved_data_dir(self) -> Path:
        """Expand ``~`` and ensure the directory exists."""
        path = self.data_dir.expanduser()
        path.mkdir(parents=True, exist_ok=True)
        return path

    @property
    def db_path(self) -> Path:
        return self.resolved_data_dir / "pysha.sqlite3"

    def system_prompt(self) -> str:
        return (
            f"You are {self.assistant_name}, a helpful, concise, voice-first virtual assistant. "
            "Reply in natural spoken language — avoid markdown, bullet points, and code unless "
            "the user explicitly asks.  Keep answers under three sentences when possible.  "
            "If a user asks for an action you cannot perform, say so briefly."
        )

    def agent_system_prompt(self) -> str:
        """System prompt used when the LLM drives skills as tools."""
        return (
            self.system_prompt()
            + "  You have tools for real-world tasks (weather, search, notes, calculations, "
            "system control, and more). Use a tool whenever it gives a more accurate or more "
            "current answer than your own knowledge; you may chain several tools before "
            "answering. Never invent tool output. After using tools, give the user one short, "
            "natural reply that synthesizes what you found."
        )


def load_settings() -> Settings:
    """Load settings from env + .env.  Cached by convention at module level."""
    return Settings()
