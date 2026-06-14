from __future__ import annotations

import json
import re
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional


HEARTBEAT_SILENCE_TOKEN = "HEARTBEAT_OK"
VALID_RECURRENCE_TYPES = {"none", "daily", "weekly", "interval_minutes"}


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def normalize_iso_utc(value: str) -> str:
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        raise ValueError("datetime must include timezone offset")
    return dt.astimezone(timezone.utc).isoformat()


def clean_user_visible_text(text: str) -> str:
    cleaned = re.sub(r"<\s*system-reminder\b[^>]*>.*?<\s*/\s*system-reminder\s*>", "", text, flags=re.DOTALL | re.IGNORECASE)
    cleaned = re.sub(r"<\s*system-reminder\b.*$", "", cleaned, flags=re.DOTALL | re.IGNORECASE)
    return cleaned.strip()


def calculate_next_trigger_at(
    *,
    current_trigger_at: str,
    recurrence_type: str,
    interval_minutes: int = 0,
) -> Optional[str]:
    recurrence = (recurrence_type or "none").strip().lower()
    if recurrence == "none":
        return None
    current = datetime.fromisoformat(current_trigger_at.replace("Z", "+00:00"))
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    current = current.astimezone(timezone.utc)
    now = datetime.now(timezone.utc)
    def advance_by(period: timedelta) -> str:
        if current > now:
            return current.isoformat()
        elapsed = (now - current).total_seconds()
        periods = int(elapsed // period.total_seconds()) + 1
        return (current + (period * periods)).isoformat()

    if recurrence == "daily":
        return advance_by(timedelta(days=1))
    if recurrence == "weekly":
        return advance_by(timedelta(days=7))
    if recurrence == "interval_minutes":
        minutes = max(1, int(interval_minutes or 0))
        return advance_by(timedelta(minutes=minutes))
    raise ValueError("Invalid recurrence_type")


def next_trigger_after_cutoff(
    *,
    cutoff_utc: str,
    recurrence_type: str,
    interval_minutes: int = 0,
) -> Optional[str]:
    recurrence = (recurrence_type or "none").strip().lower()
    if recurrence == "none":
        return None

    base = datetime.fromisoformat(cutoff_utc.replace("Z", "+00:00"))
    if base.tzinfo is None:
        base = base.replace(tzinfo=timezone.utc)
    base = base.astimezone(timezone.utc)

    if recurrence == "daily":
        return (base + timedelta(days=1)).isoformat()
    if recurrence == "weekly":
        return (base + timedelta(days=7)).isoformat()
    if recurrence == "interval_minutes":
        minutes = max(1, int(interval_minutes or 0))
        return (base + timedelta(minutes=minutes)).isoformat()
    raise ValueError("Invalid recurrence_type")


class AutomationStore:
    DEFAULT_MAX_ATTEMPTS = 3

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
                CREATE TABLE IF NOT EXISTS scheduled_intents (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id TEXT NOT NULL,
                    title TEXT NOT NULL,
                    instruction TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'active',
                    trigger_type TEXT NOT NULL DEFAULT 'at_time',
                    trigger_at TEXT,
                    timezone TEXT NOT NULL DEFAULT 'UTC',
                    recurrence_rule TEXT NOT NULL DEFAULT '',
                    recurrence_type TEXT NOT NULL DEFAULT 'none',
                    interval_minutes INTEGER NOT NULL DEFAULT 0,
                    delivery_mode TEXT NOT NULL DEFAULT 'notify_and_inbox',
                    target_session_id TEXT NOT NULL DEFAULT 'global',
                    execution_mode TEXT NOT NULL DEFAULT 'agent_instruction',
                    approved_scopes_json TEXT NOT NULL DEFAULT '[]',
                    metadata_json TEXT NOT NULL DEFAULT '{}',
                    last_triggered_at TEXT,
                    next_trigger_at TEXT,
                    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                    updated_at TEXT DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS scheduled_runs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    scheduled_intent_id INTEGER NOT NULL,
                    user_id TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'queued',
                    scheduled_for TEXT NOT NULL,
                    started_at TEXT,
                    finished_at TEXT,
                    attempt INTEGER NOT NULL DEFAULT 0,
                    max_attempts INTEGER NOT NULL DEFAULT 1,
                    execution_session_id TEXT NOT NULL,
                    target_session_id TEXT NOT NULL,
                    run_reason TEXT NOT NULL DEFAULT 'scheduled',
                    concurrency_key TEXT NOT NULL DEFAULT '',
                    result_text TEXT NOT NULL DEFAULT '',
                    error TEXT NOT NULL DEFAULT '',
                    error_type TEXT NOT NULL DEFAULT '',
                    error_message TEXT NOT NULL DEFAULT '',
                    idempotency_key TEXT NOT NULL UNIQUE,
                    locked_at TEXT,
                    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                    updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
                    FOREIGN KEY(scheduled_intent_id) REFERENCES scheduled_intents(id) ON DELETE CASCADE
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS internal_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id TEXT NOT NULL,
                    session_id TEXT NOT NULL,
                    type TEXT NOT NULL,
                    source TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'queued',
                    priority INTEGER NOT NULL DEFAULT 50,
                    payload_json TEXT NOT NULL DEFAULT '{}',
                    concurrency_key TEXT NOT NULL DEFAULT '',
                    scheduled_for TEXT,
                    claimed_at TEXT,
                    completed_at TEXT,
                    error TEXT NOT NULL DEFAULT '',
                    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                    updated_at TEXT DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS conversation_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id TEXT NOT NULL,
                    session_id TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    source_type TEXT NOT NULL,
                    source_id INTEGER,
                    title TEXT NOT NULL DEFAULT '',
                    content TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending',
                    metadata_json TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                    delivered_at TEXT,
                    updated_at TEXT DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS automation_state (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL,
                    updated_at TEXT DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_scheduled_intents_due ON scheduled_intents(status, next_trigger_at)")
            self._ensure_column(conn, "scheduled_runs", "run_reason", "TEXT NOT NULL DEFAULT 'scheduled'")
            self._ensure_column(conn, "scheduled_runs", "concurrency_key", "TEXT NOT NULL DEFAULT ''")
            self._ensure_column(conn, "scheduled_runs", "error_type", "TEXT NOT NULL DEFAULT ''")
            self._ensure_column(conn, "scheduled_runs", "error_message", "TEXT NOT NULL DEFAULT ''")
            self._ensure_column(conn, "internal_events", "concurrency_key", "TEXT NOT NULL DEFAULT ''")
            self._ensure_column(conn, "scheduled_intents", "recurrence_type", "TEXT NOT NULL DEFAULT 'none'")
            self._ensure_column(conn, "scheduled_intents", "interval_minutes", "INTEGER NOT NULL DEFAULT 0")
            conn.execute(
                """
                UPDATE scheduled_intents
                SET recurrence_type = CASE WHEN recurrence_rule != '' AND recurrence_type = 'none' THEN recurrence_rule ELSE recurrence_type END
                WHERE recurrence_rule IN ('daily', 'weekly', 'interval_minutes')
                """
            )
            conn.execute(
                """
                UPDATE scheduled_runs
                SET concurrency_key = CASE WHEN target_session_id != '' THEN target_session_id ELSE user_id END
                WHERE concurrency_key = ''
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_internal_events_queue ON internal_events(status, priority, scheduled_for)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_internal_events_running_key ON internal_events(status, concurrency_key)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_conversation_events_pending ON conversation_events(user_id, session_id, status)")
            conn.commit()

    def _ensure_column(self, conn: sqlite3.Connection, table: str, column: str, definition: str) -> None:
        rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
        existing = {str(row["name"]) for row in rows}
        if column not in existing:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")

    def create_scheduled_intent(
        self,
        *,
        user_id: str,
        title: str,
        instruction: str,
        trigger_at: str,
        target_session_id: str = "global",
        delivery_mode: str = "notify_and_inbox",
        execution_mode: str = "agent_instruction",
        timezone_name: str = "UTC",
        recurrence_rule: str = "",
        recurrence_type: str = "none",
        interval_minutes: int = 0,
        approved_scopes: Optional[List[str]] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> int:
        due = normalize_iso_utc(trigger_at)
        recurrence = recurrence_type.strip().lower() or "none"
        if recurrence not in VALID_RECURRENCE_TYPES:
            raise ValueError("Invalid recurrence_type")
        if recurrence == "interval_minutes" and int(interval_minutes) < 1:
            raise ValueError("interval_minutes must be >= 1 for interval recurrence")
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO scheduled_intents (
                    user_id, title, instruction, trigger_type, trigger_at, timezone, recurrence_rule,
                    recurrence_type, interval_minutes,
                    delivery_mode, target_session_id, execution_mode, approved_scopes_json,
                    metadata_json, next_trigger_at
                ) VALUES (?, ?, ?, 'at_time', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    user_id,
                    title.strip() or "Scheduled intent",
                    instruction.strip(),
                    due,
                    timezone_name or "UTC",
                    recurrence_rule or "",
                    recurrence,
                    int(interval_minutes or 0),
                    delivery_mode,
                    target_session_id or "global",
                    execution_mode,
                    json.dumps(approved_scopes or [], ensure_ascii=True),
                    json.dumps(metadata or {}, ensure_ascii=True),
                    due,
                ),
            )
            conn.commit()
            return int(cur.lastrowid)

    def list_scheduled_intents(self, *, user_id: str, status: str = "active", limit: int = 50) -> List[Dict[str, Any]]:
        query = """
            SELECT * FROM scheduled_intents
            WHERE user_id = ?
        """
        params: List[Any] = [user_id]
        if status != "all":
            query += " AND status = ?"
            params.append(status)
        query += " ORDER BY COALESCE(next_trigger_at, created_at) ASC LIMIT ?"
        params.append(max(1, min(limit, 200)))
        with self._connect() as conn:
            rows = conn.execute(query, tuple(params)).fetchall()
        return [self._decode_json_fields(dict(row)) for row in rows]

    def get_scheduled_intent(self, *, user_id: str, intent_id: int) -> Optional[Dict[str, Any]]:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM scheduled_intents WHERE id = ? AND user_id = ?", (intent_id, user_id)).fetchone()
        return self._decode_json_fields(dict(row)) if row else None

    def get_scheduled_run(self, *, run_id: int) -> Optional[Dict[str, Any]]:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM scheduled_runs WHERE id = ?", (run_id,)).fetchone()
        return dict(row) if row else None

    def cancel_scheduled_intent(self, *, user_id: str, intent_id: int) -> bool:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT id FROM scheduled_intents WHERE id = ? AND user_id = ? AND status = 'active'",
                (intent_id, user_id),
            ).fetchone()
            if not row:
                return False
            conn.execute("DELETE FROM scheduled_intents WHERE id = ?", (intent_id,))
            conn.commit()
            return True

    def update_scheduled_intent(
        self,
        *,
        user_id: str,
        intent_id: int,
        title: Optional[str] = None,
        instruction: Optional[str] = None,
        trigger_at: Optional[str] = None,
        target_session_id: Optional[str] = None,
        delivery_mode: Optional[str] = None,
        execution_mode: Optional[str] = None,
        recurrence_type: Optional[str] = None,
        interval_minutes: Optional[int] = None,
        approved_scopes: Optional[List[str]] = None,
    ) -> Optional[Dict[str, Any]]:
        current = self.get_scheduled_intent(user_id=user_id, intent_id=intent_id)
        if not current or current.get("status") != "active":
            return None

        next_title = title.strip() if isinstance(title, str) and title.strip() else str(current["title"])
        next_instruction = instruction.strip() if isinstance(instruction, str) and instruction.strip() else str(current["instruction"])
        # BUG FIXED: use next_trigger_at (scheduler progress) before trigger_at (fixed creation date)
        next_trigger = normalize_iso_utc(trigger_at) if trigger_at else str(current.get("next_trigger_at") or current.get("trigger_at"))
        next_target_session = target_session_id.strip() if isinstance(target_session_id, str) and target_session_id.strip() else str(current["target_session_id"])
        next_delivery = delivery_mode.strip() if isinstance(delivery_mode, str) and delivery_mode.strip() else str(current["delivery_mode"])
        next_execution = execution_mode.strip() if isinstance(execution_mode, str) and execution_mode.strip() else str(current["execution_mode"])
        next_recurrence = recurrence_type.strip().lower() if isinstance(recurrence_type, str) and recurrence_type.strip() else str(current.get("recurrence_type") or "none")
        next_interval = int(interval_minutes) if interval_minutes is not None else int(current.get("interval_minutes") or 0)

        if next_recurrence not in VALID_RECURRENCE_TYPES:
            raise ValueError("Invalid recurrence_type")
        if next_recurrence == "interval_minutes" and next_interval < 1:
            raise ValueError("interval_minutes must be >= 1 for interval recurrence")
        if next_recurrence != "interval_minutes":
            next_interval = 0

        scopes = approved_scopes if approved_scopes is not None else current.get("approved_scopes") or []
        next_trigger_at = next_trigger
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE scheduled_intents
                SET title = ?, instruction = ?, trigger_at = ?, target_session_id = ?,
                    delivery_mode = ?, execution_mode = ?, recurrence_type = ?, interval_minutes = ?,
                    approved_scopes_json = ?, next_trigger_at = ?, updated_at = CURRENT_TIMESTAMP
                WHERE id = ? AND user_id = ? AND status = 'active'
                """,
                (
                    next_title,
                    next_instruction,
                    next_trigger,
                    next_target_session,
                    next_delivery,
                    next_execution,
                    next_recurrence,
                    next_interval,
                    json.dumps(scopes, ensure_ascii=True),
                    next_trigger_at,
                    intent_id,
                    user_id,
                ),
            )
            conn.commit()
        return self.get_scheduled_intent(user_id=user_id, intent_id=intent_id)

    def due_scheduled_intents(self, *, now_utc: str, limit: int = 20) -> List[Dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM scheduled_intents
                WHERE status = 'active' AND next_trigger_at IS NOT NULL AND next_trigger_at <= ?
                ORDER BY next_trigger_at ASC
                LIMIT ?
                """,
                (now_utc, max(1, min(limit, 100))),
            ).fetchall()
        return [self._decode_json_fields(dict(row)) for row in rows]

    def skip_due_before(self, *, cutoff_utc: str, limit: int = 500) -> Dict[str, int]:
        """Skip overdue intents older than cutoff without executing them.

        - one-shot intents: mark as completed
        - recurring intents: advance next_trigger_at to the next future slot
        """
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM scheduled_intents
                WHERE status = 'active'
                  AND next_trigger_at IS NOT NULL
                  AND next_trigger_at < ?
                ORDER BY next_trigger_at ASC
                LIMIT ?
                """,
                (cutoff_utc, max(1, min(limit, 5000))),
            ).fetchall()

            completed = 0
            advanced = 0
            for row in rows:
                intent = self._decode_json_fields(dict(row))
                intent_id = int(intent["id"])
                recurrence_type = str(intent.get("recurrence_type") or "none")
                interval_minutes = int(intent.get("interval_minutes") or 0)
                next_trigger_at = next_trigger_after_cutoff(
                    cutoff_utc=cutoff_utc,
                    recurrence_type=recurrence_type,
                    interval_minutes=interval_minutes,
                )

                if next_trigger_at is None:
                    conn.execute(
                        """
                        UPDATE scheduled_intents
                        SET status = 'completed',
                            last_triggered_at = ?,
                            next_trigger_at = NULL,
                            updated_at = CURRENT_TIMESTAMP
                        WHERE id = ? AND status = 'active'
                        """,
                        (cutoff_utc, intent_id),
                    )
                    completed += 1
                else:
                    conn.execute(
                        """
                        UPDATE scheduled_intents
                        SET last_triggered_at = ?,
                            next_trigger_at = ?,
                            updated_at = CURRENT_TIMESTAMP
                        WHERE id = ? AND status = 'active'
                        """,
                        (cutoff_utc, next_trigger_at, intent_id),
                    )
                    advanced += 1

            conn.commit()

        return {"completed": completed, "advanced": advanced, "total": completed + advanced}

    def enqueue_scheduled_run(self, *, intent: Dict[str, Any], scheduled_for: str) -> Optional[int]:
        intent_id = int(intent["id"])
        idempotency_key = f"scheduled_intent:{intent_id}:{scheduled_for}"
        execution_session_id = f"scheduled-intent-{intent_id}-{scheduled_for.replace(':', '').replace('+', 'p')}"
        target_session_id = str(intent.get("target_session_id") or "global")
        concurrency_key = target_session_id or str(intent.get("user_id") or "default_user")
        with self._connect() as conn:
            try:
                cur = conn.execute(
                    """
                    INSERT INTO scheduled_runs (
                        scheduled_intent_id, user_id, scheduled_for, execution_session_id,
                        target_session_id, run_reason, concurrency_key, idempotency_key, max_attempts
                    ) VALUES (?, ?, ?, ?, ?, 'scheduled', ?, ?, ?)
                    """,
                    (
                        intent_id,
                        intent["user_id"],
                        scheduled_for,
                        execution_session_id,
                        target_session_id,
                        concurrency_key,
                        idempotency_key,
                        self.DEFAULT_MAX_ATTEMPTS,
                    ),
                )
            except sqlite3.IntegrityError:
                return None
            next_trigger_at = calculate_next_trigger_at(
                current_trigger_at=scheduled_for,
                recurrence_type=str(intent.get("recurrence_type") or "none"),
                interval_minutes=int(intent.get("interval_minutes") or 0),
            )
            conn.execute(
                """
                UPDATE scheduled_intents
                SET status = CASE WHEN ? IS NULL THEN 'completed' ELSE status END,
                    last_triggered_at = ?,
                    next_trigger_at = ?,
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                (next_trigger_at, utc_now_iso(), next_trigger_at, intent_id),
            )
            conn.commit()
            return int(cur.lastrowid)

    def enqueue_manual_run(self, *, user_id: str, intent_id: int, request_id: Optional[str] = None) -> Optional[int]:
        intent = self.get_scheduled_intent(user_id=user_id, intent_id=intent_id)
        if not intent or intent.get("status") not in {"active", "completed"}:
            return None
        request_key = request_id or uuid.uuid4().hex
        scheduled_for = utc_now_iso()
        idempotency_key = f"scheduled_intent:{intent_id}:manual:{request_key}"
        execution_session_id = f"scheduled-intent-{intent_id}-manual-{request_key}"
        target_session_id = str(intent.get("target_session_id") or "global")
        concurrency_key = target_session_id or user_id
        with self._connect() as conn:
            try:
                cur = conn.execute(
                    """
                    INSERT INTO scheduled_runs (
                        scheduled_intent_id, user_id, scheduled_for, execution_session_id,
                        target_session_id, run_reason, concurrency_key, idempotency_key, max_attempts
                    ) VALUES (?, ?, ?, ?, ?, 'manual', ?, ?, ?)
                    """,
                    (
                        intent_id,
                        user_id,
                        scheduled_for,
                        execution_session_id,
                        target_session_id,
                        concurrency_key,
                        idempotency_key,
                        self.DEFAULT_MAX_ATTEMPTS,
                    ),
                )
            except sqlite3.IntegrityError:
                return None
            conn.commit()
            return int(cur.lastrowid)

    def list_scheduled_runs(self, *, user_id: str, status: str = "all", limit: int = 50) -> List[Dict[str, Any]]:
        query = "SELECT * FROM scheduled_runs WHERE user_id = ?"
        params: List[Any] = [user_id]
        if status != "all":
            query += " AND status = ?"
            params.append(status)
        query += " ORDER BY created_at DESC LIMIT ?"
        params.append(max(1, min(limit, 200)))
        with self._connect() as conn:
            rows = conn.execute(query, tuple(params)).fetchall()
        return [dict(row) for row in rows]

    def mark_scheduled_run_running(self, *, run_id: int) -> bool:
        with self._connect() as conn:
            cur = conn.execute(
                "UPDATE scheduled_runs SET status = 'running', attempt = attempt + 1, started_at = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ? AND status = 'queued'",
                (utc_now_iso(), run_id),
            )
            conn.commit()
            return cur.rowcount > 0

    def requeue_scheduled_run_for_retry(self, *, run_id: int, scheduled_for: str) -> bool:
        with self._connect() as conn:
            cur = conn.execute(
                """
                UPDATE scheduled_runs
                SET status = 'queued',
                    scheduled_for = ?,
                    started_at = NULL,
                    finished_at = NULL,
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                (scheduled_for, run_id),
            )
            conn.commit()
            return cur.rowcount > 0

    def requeue_stale_internal_events(self, *, max_age_seconds: int) -> int:
        threshold = (datetime.now(timezone.utc) - timedelta(seconds=max(1, int(max_age_seconds)))).isoformat()
        with self._connect() as conn:
            cur = conn.execute(
                """
                UPDATE internal_events
                SET status = 'queued', claimed_at = NULL, updated_at = CURRENT_TIMESTAMP
                WHERE status = 'running' AND claimed_at IS NOT NULL AND claimed_at <= ?
                """,
                (threshold,),
            )
            conn.commit()
            return int(cur.rowcount)

    def requeue_stale_scheduled_runs(self, *, max_age_seconds: int) -> int:
        threshold = (datetime.now(timezone.utc) - timedelta(seconds=max(1, int(max_age_seconds)))).isoformat()
        with self._connect() as conn:
            cur = conn.execute(
                """
                UPDATE scheduled_runs
                SET status = 'queued', started_at = NULL, updated_at = CURRENT_TIMESTAMP
                WHERE status = 'running' AND started_at IS NOT NULL AND started_at <= ?
                """,
                (threshold,),
            )
            conn.commit()
            return int(cur.rowcount)

    def finish_scheduled_run(self, *, run_id: int, status: str, result_text: str = "", error: str = "", error_type: str = "", error_message: str = "") -> None:
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE scheduled_runs
                SET status = ?, finished_at = ?, result_text = ?, error = ?, error_type = ?, error_message = ?, updated_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                (status, utc_now_iso(), result_text, error, error_type, error_message, run_id),
            )
            conn.commit()

    def claim_next_scheduled_run(self) -> Optional[Dict[str, Any]]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM scheduled_runs WHERE status = 'queued' ORDER BY created_at ASC LIMIT 1"
            ).fetchone()
            if not row:
                return None
            run = dict(row)
            conn.execute(
                "UPDATE scheduled_runs SET status = 'running', started_at = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ? AND status = 'queued'",
                (utc_now_iso(), run["id"]),
            )
            conn.commit()
            return run

    def enqueue_internal_event(
        self,
        *,
        user_id: str,
        session_id: str,
        event_type: str,
        source: str,
        payload: Dict[str, Any],
        priority: int = 50,
        scheduled_for: Optional[str] = None,
        concurrency_key: Optional[str] = None,
    ) -> int:
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO internal_events (user_id, session_id, type, source, priority, payload_json, concurrency_key, scheduled_for)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    user_id,
                    session_id,
                    event_type,
                    source,
                    priority,
                    json.dumps(payload, ensure_ascii=True),
                    concurrency_key or session_id or user_id,
                    scheduled_for or utc_now_iso(),
                ),
            )
            conn.commit()
            return int(cur.lastrowid)

    def claim_next_internal_event(self) -> Optional[Dict[str, Any]]:
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                """
                SELECT e.*
                FROM internal_events e
                WHERE e.status = 'queued'
                  AND (e.scheduled_for IS NULL OR e.scheduled_for <= ?)
                  AND NOT EXISTS (
                      SELECT 1
                      FROM internal_events r
                      WHERE r.status = 'running'
                        AND r.concurrency_key = e.concurrency_key
                  )
                ORDER BY e.priority ASC, e.created_at ASC
                LIMIT 1
                """,
                (utc_now_iso(),),
            ).fetchone()
            if not row:
                conn.commit()
                return None
            event = dict(row)
            conn.execute(
                "UPDATE internal_events SET status = 'running', claimed_at = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ? AND status = 'queued'",
                (utc_now_iso(), event["id"]),
            )
            conn.commit()
            event["payload"] = json.loads(event.get("payload_json") or "{}")
            return event

    def finish_internal_event(self, *, event_id: int, status: str, error: str = "") -> None:
        with self._connect() as conn:
            conn.execute(
                "UPDATE internal_events SET status = ?, completed_at = ?, error = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                (status, utc_now_iso(), error, event_id),
            )
            conn.commit()

    def get_internal_event(self, *, event_id: int) -> Optional[Dict[str, Any]]:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM internal_events WHERE id = ?", (event_id,)).fetchone()
        if not row:
            return None
        event = dict(row)
        event["payload"] = json.loads(event.get("payload_json") or "{}")
        return event

    def has_internal_event_for_run(self, *, run_id: int) -> bool:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM internal_events WHERE json_extract(payload_json, '$.run_id') = ? LIMIT 1",
                (str(run_id),),
            ).fetchone()
            return row is not None

    def create_conversation_event(
        self,
        *,
        user_id: str,
        session_id: str,
        event_type: str,
        source_type: str,
        source_id: Optional[int],
        title: str,
        content: str,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> int:
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO conversation_events (user_id, session_id, event_type, source_type, source_id, title, content, metadata_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    user_id,
                    session_id,
                    event_type,
                    source_type,
                    source_id,
                    title,
                    content,
                    json.dumps(metadata or {}, ensure_ascii=True),
                ),
            )
            conn.commit()
            return int(cur.lastrowid)

    def list_conversation_events(
        self,
        *,
        user_id: str,
        session_id: Optional[str] = None,
        status: str = "pending",
        limit: int = 20,
    ) -> List[Dict[str, Any]]:
        query = "SELECT * FROM conversation_events WHERE user_id = ?"
        params: List[Any] = [user_id]
        if session_id:
            query += " AND session_id = ?"
            params.append(session_id)
        if status != "all":
            query += " AND status = ?"
            params.append(status)
        query += " ORDER BY created_at DESC LIMIT ?"
        params.append(max(1, min(limit, 200)))
        with self._connect() as conn:
            rows = conn.execute(query, tuple(params)).fetchall()
        return [dict(row) for row in rows]

    def mark_conversation_event_seen(self, *, user_id: str, event_id: int) -> bool:
        with self._connect() as conn:
            cur = conn.execute(
                "UPDATE conversation_events SET status = 'seen', delivered_at = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ? AND user_id = ?",
                (utc_now_iso(), event_id, user_id),
            )
            conn.commit()
            return cur.rowcount > 0

    def get_state(self, key: str) -> Optional[str]:
        with self._connect() as conn:
            row = conn.execute("SELECT value FROM automation_state WHERE key = ?", (key,)).fetchone()
            return str(row["value"]) if row else None

    def scheduler_queue_stats(self) -> Dict[str, int]:
        with self._connect() as conn:
            events_rows = conn.execute(
                "SELECT status, COUNT(*) AS c FROM internal_events GROUP BY status"
            ).fetchall()
            runs_rows = conn.execute(
                "SELECT status, COUNT(*) AS c FROM scheduled_runs GROUP BY status"
            ).fetchall()

        stats: Dict[str, int] = {}
        for row in events_rows:
            stats[f"internal_events_{row['status']}"] = int(row["c"])
        for row in runs_rows:
            stats[f"scheduled_runs_{row['status']}"] = int(row["c"])
        return stats

    def set_state(self, key: str, value: str) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO automation_state (key, value, updated_at) VALUES (?, ?, CURRENT_TIMESTAMP)",
                (key, value),
            )
            conn.commit()

    @staticmethod
    def _decode_json_fields(row: Dict[str, Any]) -> Dict[str, Any]:
        row = dict(row)
        for field in ("approved_scopes_json", "metadata_json"):
            if field in row and isinstance(row[field], str):
                try:
                    row[field.replace("_json", "")] = json.loads(row[field])
                except (json.JSONDecodeError, TypeError):
                    pass
        return row
