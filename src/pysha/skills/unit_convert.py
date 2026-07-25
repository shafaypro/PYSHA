"""Unit conversion skill — length, mass, volume, data, speed, and temperature.

Pure Python: factor tables to a base unit per category, with the special-case
affine handling temperature needs. No external dependencies.
"""

from __future__ import annotations

import re
from typing import Any

from pysha.skills.base import Skill, SkillContext, SkillResult

# Factor to the category's base unit (first entry of each block).
_FACTORS: dict[str, tuple[str, float]] = {
    # length (base: meter)
    "m": ("length", 1.0), "meter": ("length", 1.0), "meters": ("length", 1.0),
    "km": ("length", 1000.0), "kilometer": ("length", 1000.0), "kilometers": ("length", 1000.0),
    "cm": ("length", 0.01), "mm": ("length", 0.001),
    "mi": ("length", 1609.344), "mile": ("length", 1609.344), "miles": ("length", 1609.344),
    "yd": ("length", 0.9144), "yard": ("length", 0.9144), "yards": ("length", 0.9144),
    "ft": ("length", 0.3048), "foot": ("length", 0.3048), "feet": ("length", 0.3048),
    "in": ("length", 0.0254), "inch": ("length", 0.0254), "inches": ("length", 0.0254),
    # mass (base: kilogram)
    "kg": ("mass", 1.0), "kilogram": ("mass", 1.0), "kilograms": ("mass", 1.0),
    "g": ("mass", 0.001), "gram": ("mass", 0.001), "grams": ("mass", 0.001),
    "mg": ("mass", 1e-6),
    "lb": ("mass", 0.45359237), "lbs": ("mass", 0.45359237),
    "pound": ("mass", 0.45359237), "pounds": ("mass", 0.45359237),
    "oz": ("mass", 0.028349523125), "ounce": ("mass", 0.028349523125),
    "ounces": ("mass", 0.028349523125),
    "st": ("mass", 6.35029318), "stone": ("mass", 6.35029318),
    # volume (base: liter)
    "l": ("volume", 1.0), "liter": ("volume", 1.0), "liters": ("volume", 1.0),
    "ml": ("volume", 0.001),
    "gal": ("volume", 3.785411784), "gallon": ("volume", 3.785411784),
    "gallons": ("volume", 3.785411784),
    "qt": ("volume", 0.946352946), "quart": ("volume", 0.946352946),
    "pt": ("volume", 0.473176473), "pint": ("volume", 0.473176473),
    "cup": ("volume", 0.2365882365), "cups": ("volume", 0.2365882365),
    "floz": ("volume", 0.0295735295625),
    # data (base: byte)
    "b": ("data", 1.0), "byte": ("data", 1.0), "bytes": ("data", 1.0),
    "kb": ("data", 1e3), "mb": ("data", 1e6), "gb": ("data", 1e9), "tb": ("data", 1e12),
    "kib": ("data", 1024.0), "mib": ("data", 1024.0**2),
    "gib": ("data", 1024.0**3), "tib": ("data", 1024.0**4),
    # speed (base: m/s)
    "m/s": ("speed", 1.0), "mps": ("speed", 1.0),
    "km/h": ("speed", 1 / 3.6), "kph": ("speed", 1 / 3.6), "kmh": ("speed", 1 / 3.6),
    "mph": ("speed", 0.44704), "knot": ("speed", 0.514444), "knots": ("speed", 0.514444),
}

_TEMPERATURE = {"c", "celsius", "f", "fahrenheit", "k", "kelvin"}


def _to_celsius(value: float, unit: str) -> float:
    if unit.startswith("f"):
        return (value - 32) * 5 / 9
    if unit.startswith("k"):
        return value - 273.15
    return value


def _from_celsius(value: float, unit: str) -> float:
    if unit.startswith("f"):
        return value * 9 / 5 + 32
    if unit.startswith("k"):
        return value + 273.15
    return value


def convert(value: float, from_unit: str, to_unit: str) -> float:
    """Convert *value* between two units; raises ValueError when incompatible."""
    src, dst = from_unit.strip().lower(), to_unit.strip().lower()
    if src in _TEMPERATURE and dst in _TEMPERATURE:
        return _from_celsius(_to_celsius(value, src), dst)
    if src not in _FACTORS or dst not in _FACTORS:
        unknown = src if src not in _FACTORS else dst
        raise ValueError(f"unknown unit '{unknown}'")
    src_cat, src_factor = _FACTORS[src]
    dst_cat, dst_factor = _FACTORS[dst]
    if src_cat != dst_cat:
        raise ValueError(f"can't convert {src_cat} to {dst_cat}")
    return value * src_factor / dst_factor


class UnitConvertSkill:
    name = "unit_convert"
    description = (
        "Converts between units: length (km/miles/ft…), mass (kg/lbs…), volume "
        "(liters/gallons…), temperature (C/F/K), data (MB/GiB…), speed (km/h, mph)."
    )
    triggers = [
        r"\bconvert\b .+ \b(?:to|into|in)\b",
        r"\bhow many \w+ (?:is|are|in)\b",
    ]
    input_schema = {
        "type": "object",
        "properties": {
            "value": {"type": "number", "description": "The quantity to convert."},
            "from_unit": {"type": "string", "description": "Source unit, e.g. 'km'."},
            "to_unit": {"type": "string", "description": "Target unit, e.g. 'miles'."},
        },
        "required": ["value", "from_unit", "to_unit"],
    }

    async def run_tool(self, arguments: dict[str, Any], ctx: SkillContext) -> SkillResult:
        try:
            value = float(arguments.get("value", 0))
            result = convert(value, str(arguments.get("from_unit")), str(arguments.get("to_unit")))
        except (ValueError, TypeError) as exc:
            return SkillResult(response=f"I couldn't convert that: {exc}", handled=False)
        return SkillResult(
            response=f"{value:g} {arguments.get('from_unit')} = "
            f"{result:.6g} {arguments.get('to_unit')}",
            data={"result": result},
        )

    async def handle(self, ctx: SkillContext) -> SkillResult:
        m = re.search(
            r"\bconvert\s+(-?\d+(?:\.\d+)?)\s*([\w/°]+)\s+(?:to|into|in)\s+([\w/°]+)",
            ctx.utterance,
            re.IGNORECASE,
        )
        if not m:
            return SkillResult(
                response="Try something like 'convert 5 km to miles'.", handled=False
            )
        value = float(m.group(1))
        src, dst = m.group(2).strip("°"), m.group(3).strip("°")
        try:
            result = convert(value, src, dst)
        except ValueError as exc:
            return SkillResult(response=f"I couldn't convert that: {exc}", handled=False)
        return SkillResult(
            response=f"{value:g} {src} = {result:.6g} {dst}", data={"result": result}
        )


_: Skill = UnitConvertSkill()
