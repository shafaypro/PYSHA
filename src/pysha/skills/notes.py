"""Notes skill — persistent facts the assistant remembers across sessions.

Backed by the ``facts`` table in :class:`~pysha.core.memory.MemoryStore`, so
anything the user asks PYSHA to remember survives restarts.
"""

from __future__ import annotations

import re
from typing import Any

from pysha.skills.base import Skill, SkillContext, SkillResult


class NotesSkill:
    name = "notes"
    description = (
        "Long-term memory: save a fact the user wants remembered, recall a "
        "previously saved fact, search across everything stored, or forget one. "
        "Use whenever the user says 'remember', asks what you remember, or refers "
        "to stored personal info. For durable user preferences (name, units, tone, "
        "location) save with a 'profile:' key prefix — those are loaded into every "
        "future conversation automatically."
    )
    triggers = [
        r"\bremember (?:that )?(.+)",
        r"\bwhat (?:do you know|do you remember) about (.+)",
        r"\bforget (?:about )?(.+)",
    ]
    input_schema = {
        "type": "object",
        "properties": {
            "action": {
                "type": "string",
                "enum": ["save", "recall", "search", "forget"],
                "description": "save = store a fact, recall = exact key lookup, "
                "search = keyword search across all stored facts, forget = delete.",
            },
            "key": {
                "type": "string",
                "description": "Topic key ('birthday', 'profile:name') — or the "
                "search terms when action is 'search'.",
            },
            "value": {
                "type": "string",
                "description": "The fact to store (required for 'save').",
            },
        },
        "required": ["action", "key"],
    }

    async def run_tool(self, arguments: dict[str, Any], ctx: SkillContext) -> SkillResult:
        action = str(arguments.get("action", "recall"))
        key = str(arguments.get("key", "")).strip().lower()
        value = str(arguments.get("value", "")).strip()
        if not key:
            return SkillResult(response="I need a topic key for that note.", handled=False)
        if action == "save":
            if not value:
                return SkillResult(response="What should I remember about that?", handled=False)
            await ctx.store.set_fact(key, value)
            return SkillResult(response=f"Saved — I'll remember {key}: {value}.")
        if action == "forget":
            await ctx.store.set_fact(key, "")
            return SkillResult(response=f"Okay, I've forgotten what I knew about {key}.")
        if action == "search":
            found = await ctx.store.search_facts(key)
            if found:
                listing = "; ".join(f"{k}: {v}" for k, v in found.items())
                return SkillResult(response=f"Here's what I have: {listing}.")
            return SkillResult(response=f"Nothing stored matches '{key}'.")
        stored = await ctx.store.get_fact(key)
        if stored:
            return SkillResult(response=f"You told me {key}: {stored}.")
        return SkillResult(response=f"I don't have anything saved about {key}.")

    async def handle(self, ctx: SkillContext) -> SkillResult:
        text = ctx.utterance
        m = re.search(r"\bremember (?:that )?(.+)", text, re.IGNORECASE)
        if m:
            fact = m.group(1).strip(" ?.!")
            key = " ".join(fact.split()[:3]).lower()
            await ctx.store.set_fact(key, fact)
            return SkillResult(response=f"Got it — I'll remember that {fact}.")
        m = re.search(r"\bwhat (?:do you know|do you remember) about (.+)", text, re.IGNORECASE)
        if m:
            key = m.group(1).strip(" ?.!").lower()
            stored = await ctx.store.get_fact(key)
            if stored:
                return SkillResult(response=f"You told me: {stored}.")
            return SkillResult(response=f"I don't have anything saved about {key}.")
        m = re.search(r"\bforget (?:about )?(.+)", text, re.IGNORECASE)
        if m:
            key = m.group(1).strip(" ?.!").lower()
            await ctx.store.set_fact(key, "")
            return SkillResult(response=f"Okay, I've forgotten about {key}.")
        return SkillResult(response="", handled=False)


_: Skill = NotesSkill()
