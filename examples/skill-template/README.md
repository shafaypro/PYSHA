# PYSHA skill template

The smallest complete third-party skill package. Copy this directory, rename,
and you have a distributable PYSHA skill — under any license you like.

```bash
cp -r examples/skill-template my-skill && cd my-skill
# rename: pyproject name, entry point, package dir, class
pip install -e .
pysha plugins        # your skill appears in the pysha.skills table
pysha ask "roll 2d6" # try it
```

What to edit (see the comments in `src/pysha_skill_template/skill.py`):

| Piece | Used by | Notes |
|---|---|---|
| `name`, `description` | both modes | description is read by the LLM — say *when* to use it |
| `input_schema`, `run_tool` | agent mode | typed arguments; also exposed via `pysha serve-mcp` |
| `triggers`, `handle` | classic mode | regex fast path when no tool-capable LLM is configured |

Full authoring guide: [docs/PLUGINS.md](../../docs/PLUGINS.md).
