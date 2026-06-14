from __future__ import annotations

import re
from typing import Any, Dict

from agentify.core.tool import Tool


_ROLE_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_\-]{0,63}$")


def wrap_subagent_with_policy(
    *,
    tool: Tool,
    max_calls_per_request: int,
    max_instruction_chars: int,
) -> Tool:
    """Wrap spawn_subagent tool with per-request delegation budget guards."""

    budget = {"count": 0}
    max_calls = max(1, max_calls_per_request)
    max_chars = max(200, max_instruction_chars)
    original_func = tool.func

    def guarded_func(*args: object, **kwargs: object) -> object:
        role_name = str(kwargs.get("role_name", "")).strip()
        instructions = str(kwargs.get("instructions", ""))

        if not _ROLE_RE.match(role_name):
            return {
                "ok": False,
                "error": "Invalid role_name. Use letters/numbers/_/- and start with a letter.",
            }

        if len(instructions) > max_chars:
            return {
                "ok": False,
                "error": (
                    "Subagent instructions exceed per-call budget. "
                    f"max_instruction_chars={max_chars}"
                ),
                "max_instruction_chars": max_chars,
            }

        if budget["count"] >= max_calls:
            return {
                "ok": False,
                "error": (
                    "Subagent delegation budget exceeded for this request. "
                    f"max_calls_per_request={max_calls}"
                ),
                "max_calls_per_request": max_calls,
            }

        budget["count"] += 1
        return original_func(*args, **kwargs)

    schema: Dict[str, Any] = dict(tool.schema)
    base_description = str(schema.get("description", "")).strip()
    policy_note = (
        "Delegation policy: only for complex subtasks; keep instructions narrow; "
        f"per-request budget={max_calls}, max_instruction_chars={max_chars}."
    )
    schema["description"] = (
        f"{base_description} {policy_note}".strip() if base_description else policy_note
    )
    return Tool(schema=schema, func=guarded_func)
