from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any, Dict, List, Optional


class TaskPlanStore:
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
                CREATE TABLE IF NOT EXISTS task_plans (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    user_id TEXT NOT NULL,
                    goal TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'active',
                    outcome TEXT NOT NULL DEFAULT '',
                    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                    updated_at TEXT DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS task_plan_steps (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    plan_id INTEGER NOT NULL,
                    step_index INTEGER NOT NULL,
                    text TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending',
                    notes TEXT NOT NULL DEFAULT '',
                    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                    updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
                    UNIQUE(plan_id, step_index),
                    FOREIGN KEY(plan_id) REFERENCES task_plans(id) ON DELETE CASCADE
                )
                """
            )
            conn.commit()

    def create_plan(self, *, user_id: str, goal: str, steps: List[str]) -> Dict[str, Any]:
        with self._connect() as conn:
            cur = conn.execute(
                "INSERT INTO task_plans (user_id, goal, status) VALUES (?, ?, 'active')",
                (user_id, goal),
            )
            last_id = cur.lastrowid
            if last_id is None:
                raise RuntimeError("Failed to get insert ID for task plan")
            plan_id = last_id
            for idx, step in enumerate(steps, start=1):
                conn.execute(
                    """
                    INSERT INTO task_plan_steps (plan_id, step_index, text, status)
                    VALUES (?, ?, ?, 'pending')
                    """,
                    (plan_id, idx, step),
                )
            conn.commit()
        return self.get_plan(plan_id=plan_id, user_id=user_id) or {
            "id": plan_id,
            "goal": goal,
            "status": "active",
            "steps": [],
        }

    def list_plans(self, *, user_id: str, status: str = "active", limit: int = 20) -> List[Dict[str, Any]]:
        query = """
            SELECT id, goal, status, outcome, created_at, updated_at
            FROM task_plans
            WHERE user_id = ?
        """
        params: List[Any] = [user_id]
        if status != "all":
            query += " AND status = ?"
            params.append(status)
        query += " ORDER BY updated_at DESC LIMIT ?"
        params.append(max(1, min(limit, 100)))

        with self._connect() as conn:
            rows = conn.execute(query, tuple(params)).fetchall()

        return [self._plan_summary_from_row(dict(row)) for row in rows]

    def get_plan(self, *, plan_id: int, user_id: str) -> Optional[Dict[str, Any]]:
        with self._connect() as conn:
            plan_row = conn.execute(
                """
                SELECT id, goal, status, outcome, created_at, updated_at
                FROM task_plans
                WHERE id = ? AND user_id = ?
                """,
                (plan_id, user_id),
            ).fetchone()
            if plan_row is None:
                return None

            step_rows = conn.execute(
                """
                SELECT step_index, text, status, notes, updated_at
                FROM task_plan_steps
                WHERE plan_id = ?
                ORDER BY step_index ASC
                """,
                (plan_id,),
            ).fetchall()

        plan = dict(plan_row)
        plan["steps"] = [dict(row) for row in step_rows]
        return plan

    def update_step(
        self,
        *,
        user_id: str,
        plan_id: int,
        step_index: int,
        status: str,
        notes: str = "",
    ) -> Optional[Dict[str, Any]]:
        valid_status = {"pending", "in_progress", "completed", "cancelled"}
        if status not in valid_status:
            raise ValueError("Invalid step status")

        with self._connect() as conn:
            owner = conn.execute(
                "SELECT 1 FROM task_plans WHERE id = ? AND user_id = ?",
                (plan_id, user_id),
            ).fetchone()
            if owner is None:
                return None

            updated = conn.execute(
                """
                UPDATE task_plan_steps
                SET status = ?, notes = ?, updated_at = CURRENT_TIMESTAMP
                WHERE plan_id = ? AND step_index = ?
                """,
                (status, notes, plan_id, step_index),
            )
            if updated.rowcount == 0:
                return None

            conn.execute(
                "UPDATE task_plans SET updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                (plan_id,),
            )
            conn.commit()

        return self.get_plan(plan_id=plan_id, user_id=user_id)

    def close_plan(self, *, user_id: str, plan_id: int, outcome: str = "") -> Optional[Dict[str, Any]]:
        with self._connect() as conn:
            updated = conn.execute(
                """
                UPDATE task_plans
                SET status = 'closed', outcome = ?, updated_at = CURRENT_TIMESTAMP
                WHERE id = ? AND user_id = ?
                """,
                (outcome, plan_id, user_id),
            )
            conn.commit()
            if updated.rowcount == 0:
                return None
        return self.get_plan(plan_id=plan_id, user_id=user_id)

    def _plan_summary_from_row(self, row: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "id": row["id"],
            "goal": row["goal"],
            "status": row["status"],
            "outcome": row.get("outcome", ""),
            "created_at": row.get("created_at"),
            "updated_at": row.get("updated_at"),
        }
