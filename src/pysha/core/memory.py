"""Conversation memory and persistent storage.

Carries forward the original PYSHA's "7 ± 2" short-term memory concept while
adding long-term persistence backed by SQLite (async via aiosqlite).
"""

from __future__ import annotations

import json
from collections import deque
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import aiosqlite
import structlog

from pysha.core.engine import LLMMessage
from pysha.core.search import cosine, rank, rrf_merge

if TYPE_CHECKING:
    from pathlib import Path

logger = structlog.get_logger(__name__)

SHORT_TERM_CAPACITY = 7  # Miller's Law — 7 ± 2


@dataclass(slots=True)
class MemoryEntry:
    role: str
    content: str
    timestamp: datetime = field(default_factory=lambda: datetime.now(UTC))


#: Cap on the rolling digest of evicted turns (characters).
DIGEST_MAX_CHARS = 2000


class ConversationMemory:
    """Short-term sliding window + full conversation history for LLM context.

    Turns evicted from the sliding window aren't lost outright: a rolling
    digest keeps a compressed trace of them (newest last, capped at
    :data:`DIGEST_MAX_CHARS`) that is injected into the LLM context, so the
    model retains awareness of the earlier conversation.
    """

    def __init__(self, system_prompt: str = "", capacity: int = SHORT_TERM_CAPACITY) -> None:
        self._system_prompt = system_prompt
        self._capacity = capacity
        self._short_term: deque[MemoryEntry] = deque(maxlen=capacity)
        self._history: list[MemoryEntry] = []
        self._digest: deque[str] = deque()
        self._digest_chars = 0

    @property
    def system_prompt(self) -> str:
        return self._system_prompt

    @system_prompt.setter
    def system_prompt(self, value: str) -> None:
        self._system_prompt = value

    @property
    def digest(self) -> str:
        """Compressed trace of turns that have left the short-term window."""
        return "\n".join(self._digest)

    def add(self, role: str, content: str) -> None:
        entry = MemoryEntry(role=role, content=content)
        if len(self._short_term) == self._capacity:
            self._absorb_into_digest(self._short_term[0])
        self._short_term.append(entry)
        self._history.append(entry)

    def _absorb_into_digest(self, evicted: MemoryEntry) -> None:
        line = f"{evicted.role}: {evicted.content[:160]}"
        self._digest.append(line)
        self._digest_chars += len(line)
        while self._digest_chars > DIGEST_MAX_CHARS and self._digest:
            self._digest_chars -= len(self._digest.popleft())

    def recent(self) -> list[MemoryEntry]:
        """Return the short-term window (last *capacity* exchanges)."""
        return list(self._short_term)

    def to_llm_messages(self, *, include_system: bool = True) -> list[LLMMessage]:
        """Build the message list to send to an LLM."""
        messages: list[LLMMessage] = []
        if include_system and self._system_prompt:
            messages.append(LLMMessage(role="system", content=self._system_prompt))
        if self._digest:
            messages.append(
                LLMMessage(
                    role="system",
                    content="Earlier in this conversation (condensed):\n" + self.digest,
                )
            )
        for entry in self._short_term:
            messages.append(LLMMessage(role=entry.role, content=entry.content))
        return messages

    def load(self, entries: list[tuple[str, str]]) -> None:
        """Replace state from persisted ``(role, content)`` rows (oldest first)."""
        self.clear()
        for role, content in entries:
            self.add(role, content)

    def clear(self) -> None:
        self._short_term.clear()
        self._history.clear()
        self._digest.clear()
        self._digest_chars = 0

    def __len__(self) -> int:
        return len(self._history)


class MemoryStore:
    """Async SQLite-backed persistent memory for conversations, queries, and facts.

    When an embedding engine is attached (see :meth:`attach_embedder`), facts
    are embedded on write and fact search becomes hybrid: BM25 (lexical) and
    cosine similarity (semantic) rankings merged with reciprocal-rank fusion.
    """

    def __init__(self, db_path: Path) -> None:
        self._db_path = db_path
        self._db: aiosqlite.Connection | None = None
        self._embedder: Any | None = None

    def attach_embedder(self, embedder: Any | None) -> None:
        """Enable (or disable, with ``None``) semantic embedding of facts."""
        self._embedder = embedder

    async def open(self) -> None:
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._db = await aiosqlite.connect(str(self._db_path))
        await self._db.execute("""
            CREATE TABLE IF NOT EXISTS conversations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id TEXT NOT NULL,
                role TEXT NOT NULL,
                content TEXT NOT NULL,
                metadata TEXT DEFAULT '{}',
                created_at TEXT NOT NULL DEFAULT (datetime('now'))
            )
        """)
        await self._db.execute("""
            CREATE TABLE IF NOT EXISTS facts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                key TEXT UNIQUE NOT NULL,
                value TEXT NOT NULL,
                updated_at TEXT NOT NULL DEFAULT (datetime('now'))
            )
        """)
        await self._db.execute("""
            CREATE TABLE IF NOT EXISTS sessions (
                id TEXT PRIMARY KEY,
                title TEXT NOT NULL DEFAULT 'New chat',
                created_at TEXT NOT NULL DEFAULT (datetime('now'))
            )
        """)
        await self._db.execute("""
            CREATE TABLE IF NOT EXISTS fact_embeddings (
                key TEXT PRIMARY KEY,
                vector TEXT NOT NULL,
                updated_at TEXT NOT NULL DEFAULT (datetime('now'))
            )
        """)
        await self._db.execute("""
            CREATE TABLE IF NOT EXISTS reminders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id TEXT NOT NULL,
                text TEXT NOT NULL,
                due_at TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                created_at TEXT NOT NULL DEFAULT (datetime('now'))
            )
        """)
        await self._db.commit()
        logger.info("memory_store.opened", path=str(self._db_path))

    async def close(self) -> None:
        if self._db:
            await self._db.close()
            self._db = None

    async def save_message(
        self, session_id: str, role: str, content: str, metadata: dict[str, Any] | None = None
    ) -> None:
        assert self._db is not None
        await self._db.execute(
            "INSERT INTO conversations (session_id, role, content, metadata) VALUES (?, ?, ?, ?)",
            (session_id, role, content, json.dumps(metadata or {})),
        )
        await self._db.commit()

    async def load_session(self, session_id: str, limit: int = 50) -> list[dict[str, Any]]:
        assert self._db is not None
        cursor = await self._db.execute(
            "SELECT role, content, metadata, created_at FROM conversations "
            "WHERE session_id = ? ORDER BY id DESC LIMIT ?",
            (session_id, limit),
        )
        rows = await cursor.fetchall()
        return [
            {"role": r[0], "content": r[1], "metadata": json.loads(r[2]), "created_at": r[3]}
            for r in reversed(list(rows))
        ]

    async def set_fact(self, key: str, value: str) -> None:
        assert self._db is not None
        await self._db.execute(
            "INSERT INTO facts (key, value, updated_at) VALUES (?, ?, datetime('now')) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value, "
            "updated_at = excluded.updated_at",
            (key, value),
        )
        await self._db.commit()
        await self._update_embedding(key, value)

    async def _update_embedding(self, key: str, value: str) -> None:
        assert self._db is not None
        if not value:
            await self._db.execute("DELETE FROM fact_embeddings WHERE key = ?", (key,))
            await self._db.commit()
            return
        if self._embedder is None:
            return
        try:
            [vector] = await self._embedder.embed([f"{key}: {value}"])
        except Exception:
            logger.warning("embedding.failed", key=key, exc_info=True)
            return
        await self._db.execute(
            "INSERT INTO fact_embeddings (key, vector, updated_at) "
            "VALUES (?, ?, datetime('now')) "
            "ON CONFLICT(key) DO UPDATE SET vector = excluded.vector, "
            "updated_at = excluded.updated_at",
            (key, json.dumps(vector)),
        )
        await self._db.commit()

    async def _semantic_fact_ranking(self, query: str, limit: int) -> list[str]:
        """Fact keys ranked by cosine similarity to *query* (empty when off)."""
        assert self._db is not None
        if self._embedder is None:
            return []
        cursor = await self._db.execute(
            "SELECT e.key, e.vector FROM fact_embeddings e "
            "JOIN facts f ON f.key = e.key WHERE f.value != ''"
        )
        rows = await cursor.fetchall()
        if not rows:
            return []
        try:
            [query_vector] = await self._embedder.embed([query])
        except Exception:
            logger.warning("embedding.query_failed", exc_info=True)
            return []
        scored = [
            (cosine(query_vector, json.loads(vector)), key) for key, vector in rows
        ]
        scored.sort(key=lambda pair: -pair[0])
        return [key for score, key in scored[:limit] if score > 0.1]

    async def get_fact(self, key: str) -> str | None:
        assert self._db is not None
        cursor = await self._db.execute("SELECT value FROM facts WHERE key = ?", (key,))
        row = await cursor.fetchone()
        return row[0] if row else None

    async def list_facts(self, prefix: str = "") -> dict[str, str]:
        """Return non-empty facts, optionally restricted to keys with *prefix*."""
        assert self._db is not None
        cursor = await self._db.execute(
            "SELECT key, value FROM facts WHERE key LIKE ? AND value != '' ORDER BY key",
            (f"{prefix}%",),
        )
        return {row[0]: row[1] for row in await cursor.fetchall()}

    async def search_facts(self, query: str, limit: int = 5) -> dict[str, str]:
        """Hybrid fact search: BM25 always; + semantic cosine ranking when an
        embedder is attached, merged with reciprocal-rank fusion."""
        assert self._db is not None
        cursor = await self._db.execute(
            "SELECT key, value FROM facts WHERE value != '' ORDER BY updated_at DESC LIMIT 1000"
        )
        rows = await cursor.fetchall()
        values = {r[0]: r[1] for r in rows}
        docs: list[tuple[str, str]] = [(r[0], f"{r[0]} {r[1]}") for r in rows]
        lexical = rank(query, docs, limit=limit)
        semantic = await self._semantic_fact_ranking(query, limit)
        merged = rrf_merge([lexical, semantic], limit=limit) if semantic else lexical
        return {key: values[key] for key in merged if key in values}

    async def search_messages(
        self, query: str, limit: int = 5, session_id: str | None = None
    ) -> list[dict[str, Any]]:
        """Relevance-ranked (BM25) search across stored messages (recency-biased)."""
        assert self._db is not None
        sql = "SELECT session_id, role, content, created_at FROM conversations"
        params: list[Any] = []
        if session_id:
            sql += " WHERE session_id = ?"
            params.append(session_id)
        sql += " ORDER BY id DESC LIMIT 500"
        cursor = await self._db.execute(sql, params)
        rows = await cursor.fetchall()
        docs: list[tuple[dict[str, Any], str]] = [
            (
                {"session_id": r[0], "role": r[1], "content": r[2], "created_at": r[3]},
                r[2],
            )
            for r in rows
        ]
        return rank(query, docs, limit=limit)

    # ------------------------------------------------------------------ sessions

    async def ensure_session(self, session_id: str, title: str = "New chat") -> None:
        assert self._db is not None
        await self._db.execute(
            "INSERT OR IGNORE INTO sessions (id, title) VALUES (?, ?)", (session_id, title)
        )
        await self._db.commit()

    async def list_sessions(self) -> list[dict[str, Any]]:
        """Sessions with message counts, most recently active first."""
        assert self._db is not None
        cursor = await self._db.execute(
            "SELECT s.id, s.title, s.created_at, COUNT(c.id), MAX(c.created_at) "
            "FROM sessions s LEFT JOIN conversations c ON c.session_id = s.id "
            "GROUP BY s.id ORDER BY COALESCE(MAX(c.id), 0) DESC"
        )
        return [
            {
                "id": r[0],
                "title": r[1],
                "created_at": r[2],
                "message_count": r[3],
                "last_at": r[4],
            }
            for r in await cursor.fetchall()
        ]

    async def rename_session(self, session_id: str, title: str) -> None:
        assert self._db is not None
        await self._db.execute(
            "UPDATE sessions SET title = ? WHERE id = ?", (title[:80], session_id)
        )
        await self._db.commit()

    async def delete_session(self, session_id: str) -> None:
        assert self._db is not None
        await self._db.execute("DELETE FROM conversations WHERE session_id = ?", (session_id,))
        await self._db.execute("DELETE FROM sessions WHERE id = ?", (session_id,))
        await self._db.commit()

    # ------------------------------------------------------------------ reminders

    async def add_reminder(self, session_id: str, text: str, due_at: datetime) -> int:
        assert self._db is not None
        cursor = await self._db.execute(
            "INSERT INTO reminders (session_id, text, due_at) VALUES (?, ?, ?)",
            (session_id, text, due_at.astimezone(UTC).isoformat()),
        )
        await self._db.commit()
        return cursor.lastrowid or 0

    async def pending_reminders(self) -> list[dict[str, Any]]:
        assert self._db is not None
        cursor = await self._db.execute(
            "SELECT id, session_id, text, due_at FROM reminders "
            "WHERE status = 'pending' ORDER BY due_at"
        )
        return [
            {"id": r[0], "session_id": r[1], "text": r[2], "due_at": r[3]}
            for r in await cursor.fetchall()
        ]

    async def due_reminders(self, now: datetime) -> list[dict[str, Any]]:
        assert self._db is not None
        cursor = await self._db.execute(
            "SELECT id, session_id, text, due_at FROM reminders "
            "WHERE status = 'pending' AND due_at <= ? ORDER BY due_at",
            (now.astimezone(UTC).isoformat(),),
        )
        return [
            {"id": r[0], "session_id": r[1], "text": r[2], "due_at": r[3]}
            for r in await cursor.fetchall()
        ]

    async def resolve_reminder(self, reminder_id: int, status: str = "done") -> bool:
        assert self._db is not None
        cursor = await self._db.execute(
            "UPDATE reminders SET status = ? WHERE id = ? AND status = 'pending'",
            (status, reminder_id),
        )
        await self._db.commit()
        return cursor.rowcount > 0
