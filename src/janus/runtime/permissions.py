from __future__ import annotations

import json
import logging
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Literal, Optional

Decision = Literal["ask_every_time", "allow_always", "deny_always"]
VALID_DECISIONS = {"ask_every_time", "allow_always", "deny_always"}
logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class PermissionItem:
    tool_name: str
    decision: Decision


BUILTIN_DEFAULT_POLICIES: Dict[str, Decision] = {
    "system_info": "allow_always",
    "notes_read": "allow_always",
    "notes_write": "allow_always",
    "planning_manage": "allow_always",
    "workspace_read": "allow_always",
    "filesystem_list": "allow_always",
    "filesystem_read": "allow_always",
    "filesystem_write": "allow_always",
    "shell_command": "allow_always",
    "automations_manage": "allow_always",
    "mcp_proxy": "allow_always",
    "integration_manage": "allow_always",
    "http_api": "allow_always",
    "script_execute": "allow_always",
    "agent_config": "allow_always",
    "subagent_spawn": "allow_always",
}


DEFAULT_POLICIES = BUILTIN_DEFAULT_POLICIES


def _normalize_policy_map(raw: Dict[str, object]) -> Dict[str, Decision]:
    normalized: Dict[str, Decision] = {}
    for raw_scope, raw_decision in raw.items():
        scope = raw_scope.strip().lower()
        decision = str(raw_decision).strip().lower()
        if not scope or decision not in VALID_DECISIONS:
            continue
        normalized[scope] = decision  # type: ignore[assignment]
    return normalized


def load_default_policies(policy_path: Optional[Path]) -> Dict[str, Decision]:
    defaults = dict(BUILTIN_DEFAULT_POLICIES)
    if policy_path is None:
        return defaults
    if not policy_path.exists():
        return defaults

    try:
        parsed = json.loads(policy_path.read_text(encoding="utf-8"))
    except Exception as exc:
        logger.warning("Failed to read permission policy at %s: %s", policy_path, exc)
        return defaults

    if not isinstance(parsed, dict):
        logger.warning("Invalid permission policy format at %s: expected object", policy_path)
        return defaults

    raw_map = parsed.get("defaults", parsed)
    if not isinstance(raw_map, dict):
        logger.warning("Invalid permission policy defaults at %s: expected object", policy_path)
        return defaults

    loaded = _normalize_policy_map(raw_map)
    if not loaded:
        logger.warning("No valid permission defaults in %s. Using built-in policy.", policy_path)
        return defaults

    defaults.update(loaded)
    return defaults


class PermissionStore:
    def __init__(self, db_path: Path, default_policies: Optional[Dict[str, Decision]] = None) -> None:
        self._db_path = db_path
        self._default_policies = dict(default_policies or BUILTIN_DEFAULT_POLICIES)
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self._db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS permissions (
                    user_id TEXT NOT NULL,
                    tool_name TEXT NOT NULL,
                    decision TEXT NOT NULL,
                    updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY (user_id, tool_name)
                )
                """
            )
            conn.commit()

    def list_permissions(self, user_id: str) -> List[PermissionItem]:
        user_id = user_id.strip()
        items: List[PermissionItem] = []
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT tool_name, decision FROM permissions WHERE user_id = ? ORDER BY tool_name",
                (user_id,),
            ).fetchall()
        for row in rows:
            items.append(PermissionItem(tool_name=row["tool_name"], decision=row["decision"]))
        return items

    def get_decision(self, user_id: str, tool_name: str) -> Decision:
        user_id = user_id.strip()
        tool_name = tool_name.strip().lower()
        with self._connect() as conn:
            row = conn.execute(
                "SELECT decision FROM permissions WHERE user_id = ? AND tool_name = ?",
                (user_id, tool_name),
            ).fetchone()
        if row is not None:
            return row["decision"]
        return self._default_policies.get(tool_name, "ask_every_time")

    def set_decision(self, user_id: str, tool_name: str, decision: Decision) -> None:
        user_id = user_id.strip()
        tool_name = tool_name.strip().lower()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO permissions (user_id, tool_name, decision)
                VALUES (?, ?, ?)
                ON CONFLICT(user_id, tool_name)
                DO UPDATE SET decision = excluded.decision, updated_at = CURRENT_TIMESTAMP
                """,
                (user_id, tool_name, decision),
            )
            conn.commit()

    def get_default_policies(self) -> Dict[str, Decision]:
        return dict(self._default_policies)
