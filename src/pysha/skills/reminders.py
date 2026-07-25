"""Reminders skill — schedule one-off reminders that fire even after restarts.

Reminders persist in the SQLite store; the assistant's background scheduler
emits a ``reminder.due`` event when one comes due, which UIs surface as a
notification (and the web UI can speak aloud).
"""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from typing import Any

from pysha.skills.base import Skill, SkillContext, SkillResult


class RemindersSkill:
    name = "reminders"
    description = (
        "Set, list, or cancel reminders ('remind me to stretch in 20 minutes'). "
        "Reminders persist across restarts and fire as notifications when due."
    )
    triggers = [
        r"\bremind me\b",
        r"\bset a reminder\b",
        r"\b(?:list|show) (?:my )?reminders\b",
    ]
    input_schema = {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": ["set", "list", "cancel"],
                "description": "set = create a reminder, list = show pending, cancel = remove.",
            },
            "text": {
                "type": "string",
                "description": "What to remind the user about (for 'set').",
            },
            "in_minutes": {
                "type": "number",
                "description": "Minutes from now until the reminder fires (for 'set').",
            },
            "reminder_id": {
                "type": "integer",
                "description": "Reminder id to cancel (from 'list').",
            },
        },
        "required": ["action"],
    }

    async def run_tool(self, arguments: dict[str, Any], ctx: SkillContext) -> SkillResult:
        action = str(arguments.get("action", "list"))
        if action == "set":
            text = str(arguments.get("text", "")).strip()
            minutes = float(arguments.get("in_minutes", 0) or 0)
            return await self._set(ctx, text, minutes)
        if action == "cancel":
            reminder_id = int(arguments.get("reminder_id", 0) or 0)
            ok = await ctx.store.resolve_reminder(reminder_id, status="cancelled")
            if ok:
                return SkillResult(response=f"Cancelled reminder #{reminder_id}.")
            return SkillResult(response=f"No pending reminder #{reminder_id}.", handled=False)
        return await self._list(ctx)

    async def handle(self, ctx: SkillContext) -> SkillResult:
        text = ctx.utterance
        if re.search(r"\b(?:list|show) (?:my )?reminders\b", text, re.IGNORECASE):
            return await self._list(ctx)
        m = re.search(
            r"\bremind me (?:to )?(.+?) in (\d+(?:\.\d+)?) ?(minutes?|mins?|hours?|hrs?)\b",
            text,
            re.IGNORECASE,
        )
        if m:
            what, amount, unit = m.group(1).strip(), float(m.group(2)), m.group(3).lower()
            minutes = amount * 60 if unit.startswith(("hour", "hr")) else amount
            return await self._set(ctx, what, minutes)
        return SkillResult(
            response="Tell me what to remind you about and when, "
            "e.g. 'remind me to stretch in 20 minutes'.",
            handled=False,
        )

    @staticmethod
    async def _set(ctx: SkillContext, text: str, minutes: float) -> SkillResult:
        if not text or minutes <= 0:
            return SkillResult(
                response="I need both a reminder text and a positive number of minutes.",
                handled=False,
            )
        due = datetime.now(UTC) + timedelta(minutes=minutes)
        session_id = str(ctx.extras.get("session_id", ""))
        reminder_id = await ctx.store.add_reminder(session_id, text, due)
        when = f"{minutes:g} minute{'s' if minutes != 1 else ''}"
        return SkillResult(
            response=f"Okay — I'll remind you to {text} in {when} (reminder #{reminder_id}).",
            data={"id": reminder_id, "due_at": due.isoformat()},
        )

    @staticmethod
    async def _list(ctx: SkillContext) -> SkillResult:
        pending = await ctx.store.pending_reminders()
        if not pending:
            return SkillResult(response="You have no pending reminders.")
        lines = ", ".join(f"#{r['id']}: {r['text']} (due {r['due_at']})" for r in pending)
        return SkillResult(response=f"Pending reminders — {lines}.")


_: Skill = RemindersSkill()
