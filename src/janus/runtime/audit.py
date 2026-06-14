from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any, Dict, List, Optional


class AuditStore:
    def __init__(self, db_path: Path) -> None:
        self._db_path = db_path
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
                CREATE TABLE IF NOT EXISTS audit_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    correlation_id TEXT,
                    user_id TEXT,
                    event_type TEXT NOT NULL,
                    payload_json TEXT,
                    result_json TEXT,
                    created_at TEXT DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
            conn.commit()

    def record(
        self,
        *,
        event_type: str,
        correlation_id: Optional[str],
        user_id: Optional[str],
        payload: Optional[Dict[str, Any]] = None,
        result: Optional[Dict[str, Any]] = None,
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO audit_events (correlation_id, user_id, event_type, payload_json, result_json)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    correlation_id,
                    user_id,
                    event_type,
                    json.dumps(payload or {}, ensure_ascii=True),
                    json.dumps(result or {}, ensure_ascii=True),
                ),
            )
            conn.commit()

    def list_events(self, *, user_id: Optional[str] = None, limit: int = 100) -> List[Dict[str, Any]]:
        cap = max(1, min(limit, 500))
        with self._connect() as conn:
            if user_id:
                rows = conn.execute(
                    """
                    SELECT id, correlation_id, user_id, event_type, payload_json, result_json, created_at
                    FROM audit_events
                    WHERE user_id = ?
                    ORDER BY id DESC
                    LIMIT ?
                    """,
                    (user_id, cap),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT id, correlation_id, user_id, event_type, payload_json, result_json, created_at
                    FROM audit_events
                    ORDER BY id DESC
                    LIMIT ?
                    """,
                    (cap,),
                ).fetchall()

        out: List[Dict[str, Any]] = []
        for row in rows:
            out.append(
                {
                    "id": row["id"],
                    "correlation_id": row["correlation_id"],
                    "user_id": row["user_id"],
                    "event_type": row["event_type"],
                    "payload": json.loads(row["payload_json"] or "{}"),
                    "result": json.loads(row["result_json"] or "{}"),
                    "created_at": row["created_at"],
                }
            )
        return out
