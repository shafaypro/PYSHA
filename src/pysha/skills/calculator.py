"""Calculator skill — safe arithmetic evaluation (no eval, AST-based)."""

from __future__ import annotations

import ast
import math
import operator
import re
from typing import Any

from pysha.skills.base import Skill, SkillContext, SkillResult

_BIN_OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}
_UNARY_OPS = {ast.UAdd: operator.pos, ast.USub: operator.neg}
_FUNCTIONS = {
    "sqrt": math.sqrt,
    "sin": math.sin,
    "cos": math.cos,
    "tan": math.tan,
    "log": math.log,
    "log10": math.log10,
    "exp": math.exp,
    "abs": abs,
    "round": round,
    "floor": math.floor,
    "ceil": math.ceil,
}
_CONSTANTS = {"pi": math.pi, "e": math.e, "tau": math.tau}


def _evaluate(node: ast.AST) -> float:
    if isinstance(node, ast.Expression):
        return _evaluate(node.body)
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        return node.value
    if isinstance(node, ast.Name) and node.id in _CONSTANTS:
        return _CONSTANTS[node.id]
    if isinstance(node, ast.BinOp) and type(node.op) in _BIN_OPS:
        return _BIN_OPS[type(node.op)](_evaluate(node.left), _evaluate(node.right))
    if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY_OPS:
        return _UNARY_OPS[type(node.op)](_evaluate(node.operand))
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id in _FUNCTIONS
        and not node.keywords
    ):
        return _FUNCTIONS[node.func.id](*(_evaluate(a) for a in node.args))
    raise ValueError(f"Unsupported expression element: {ast.dump(node)[:60]}")


class CalculatorSkill:
    name = "calculator"
    description = (
        "Evaluates math expressions exactly: arithmetic, powers, sqrt, trig, "
        "logarithms, and constants pi/e. Use for any numeric computation."
    )
    triggers = [
        r"\b(?:calculate|compute|evaluate)\b",
        r"^\s*[-+(]?\d[\d\s+\-*/().%^]*$",
    ]
    input_schema = {
        "type": "object",
        "properties": {
            "expression": {
                "type": "string",
                "description": "Math expression in Python syntax, e.g. 'sqrt(2) * (3 + 4) ** 2'.",
            }
        },
        "required": ["expression"],
    }

    async def run_tool(self, arguments: dict[str, Any], ctx: SkillContext) -> SkillResult:
        expression = str(arguments.get("expression", "")).strip()
        return self._calculate(expression)

    async def handle(self, ctx: SkillContext) -> SkillResult:
        expression = re.sub(
            r"\b(?:calculate|compute|evaluate|what\s+is)\b", "", ctx.utterance, flags=re.IGNORECASE
        ).strip(" ?.!")
        return self._calculate(expression.replace("^", "**"))

    @staticmethod
    def _calculate(expression: str) -> SkillResult:
        if not expression:
            return SkillResult(response="What should I calculate?")
        try:
            tree = ast.parse(expression, mode="eval")
            value = _evaluate(tree)
        except (ValueError, SyntaxError, ZeroDivisionError, OverflowError) as exc:
            return SkillResult(response=f"I couldn't evaluate that: {exc}", handled=False)
        pretty = f"{value:g}" if isinstance(value, float) else str(value)
        return SkillResult(response=f"{expression} = {pretty}", data={"result": value})


_: Skill = CalculatorSkill()
