"""Time and date queries."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pysha.skills.base import Skill, SkillContext, SkillResult


class DateTimeSkill:
    name = "datetime"
    description = "Tells the current local time, date, or day of the week."
    triggers = [
        r"\bwhat('?s| is) the time\b",
        r"\bwhat time is it\b",
        r"\bcurrent time\b",
        r"\bwhat('?s| is) the date\b",
        r"\btoday'?s date\b",
        r"\bwhat day is it\b",
    ]
    input_schema = {
        "type": "object",
        "properties": {
            "unit": {
                "type": "string",
                "enum": ["time", "date", "day"],
                "description": "Which value to report.",
            }
        },
        "required": ["unit"],
    }

    async def run_tool(self, arguments: dict[str, Any], ctx: SkillContext) -> SkillResult:
        return self._report(str(arguments.get("unit", "date")))

    async def handle(self, ctx: SkillContext) -> SkillResult:
        lowered = ctx.utterance.lower()
        if "time" in lowered:
            return self._report("time")
        if "day" in lowered and "date" not in lowered:
            return self._report("day")
        return self._report("date")

    @staticmethod
    def _report(unit: str) -> SkillResult:
        now = datetime.now()
        if unit == "time":
            return SkillResult(response=f"It's {now.strftime('%I:%M %p')}.")
        if unit == "day":
            return SkillResult(response=f"Today is {now.strftime('%A')}.")
        return SkillResult(response=f"Today is {now.strftime('%A, %B %d, %Y')}.")


# Ensure the class satisfies the Skill protocol at import time.
_: Skill = DateTimeSkill()
