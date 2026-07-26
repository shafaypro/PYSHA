"""A complete example skill: rolls dice.

Copy this file, rename the class, and edit four things:

1. ``name`` — the tool/skill identifier.
2. ``description`` — written FOR THE LLM: say *when* to use the skill.
3. ``input_schema`` + ``run_tool`` — the agent-mode contract.
4. ``triggers`` + ``handle`` — the classic-mode regex fast path.

Both modes are optional to customize: without ``input_schema``/``run_tool``
the agent wraps the skill with a default ``{"query": string}`` schema.
"""

from __future__ import annotations

import random
import re
from typing import Any

from pysha.skills.base import Skill, SkillContext, SkillResult


class DiceSkill:
    name = "dice"
    description = (
        "Rolls dice. Use whenever the user wants a dice roll, a random number "
        "from dice, or asks to 'roll 2d6' style expressions."
    )
    triggers = [r"\broll (?:a |the )?(?:\d*d\d+|dice|die)\b"]
    input_schema = {
        "type": "object",
        "properties": {
            "count": {"type": "integer", "description": "Number of dice (default 1)."},
            "sides": {"type": "integer", "description": "Sides per die (default 6)."},
        },
        "required": [],
    }

    async def run_tool(self, arguments: dict[str, Any], ctx: SkillContext) -> SkillResult:
        count = max(1, min(100, int(arguments.get("count", 1) or 1)))
        sides = max(2, min(1000, int(arguments.get("sides", 6) or 6)))
        return self._roll(count, sides)

    async def handle(self, ctx: SkillContext) -> SkillResult:
        m = re.search(r"\b(\d*)d(\d+)\b", ctx.utterance, re.IGNORECASE)
        count = int(m.group(1) or 1) if m else 1
        sides = int(m.group(2)) if m else 6
        return self._roll(max(1, min(100, count)), max(2, min(1000, sides)))

    @staticmethod
    def _roll(count: int, sides: int) -> SkillResult:
        rolls = [random.randint(1, sides) for _ in range(count)]
        detail = " + ".join(map(str, rolls)) if count > 1 else str(rolls[0])
        return SkillResult(
            response=f"Rolled {count}d{sides}: {detail} = {sum(rolls)}",
            data={"rolls": rolls, "total": sum(rolls)},
        )


_: Skill = DiceSkill()  # static protocol check at import time
