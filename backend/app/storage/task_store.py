from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


class TaskStore:
    """Thread-safe persistent SQLite store for A2A tasks, release verdict history, follow-ups, and spend caps."""

    def __init__(self, db_path: str) -> None:
        self._db_path = db_path
        if db_path != ":memory:":
            Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS a2a_tasks (
                    task_id TEXT PRIMARY KEY,
                    context_id TEXT,
                    release_key TEXT,
                    state TEXT NOT NULL,
                    result_json TEXT,
                    error_message TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS release_history (
                    release_key TEXT PRIMARY KEY,
                    last_verdict TEXT NOT NULL,
                    open_blockers_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS follow_up_tasks (
                    release_key TEXT NOT NULL,
                    blocker_id TEXT NOT NULL,
                    created_issue_key TEXT NOT NULL,
                    created_issue_url TEXT NOT NULL,
                    owner TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    PRIMARY KEY (release_key, blocker_id)
                )
                """
            )
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS daily_spend (
                    spend_date TEXT PRIMARY KEY,
                    amount_usd REAL NOT NULL DEFAULT 0.0
                )
                """
            )
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS evaluation_audit (
                    audit_id TEXT PRIMARY KEY,
                    release_key TEXT NOT NULL,
                    verdict TEXT NOT NULL,
                    invoking_user_hash TEXT NOT NULL,
                    model_name TEXT NOT NULL,
                    latency_ms INTEGER NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def upsert_task(
        self,
        task_id: str,
        state: str,
        release_key: str | None = None,
        context_id: str | None = None,
        result: dict[str, Any] | None = None,
        error_message: str | None = None,
    ) -> None:
        now = datetime.now(timezone.utc).isoformat()
        result_json = json.dumps(result) if result is not None else None
        with self._lock, self._conn:
            self._conn.execute(
                """
                INSERT INTO a2a_tasks (task_id, context_id, release_key, state, result_json, error_message, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(task_id) DO UPDATE SET
                    state = excluded.state,
                    release_key = COALESCE(excluded.release_key, a2a_tasks.release_key),
                    context_id = COALESCE(excluded.context_id, a2a_tasks.context_id),
                    result_json = excluded.result_json,
                    error_message = excluded.error_message,
                    updated_at = excluded.updated_at
                """,
                (task_id, context_id, release_key, state, result_json, error_message, now, now),
            )

    def get_task(self, task_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM a2a_tasks WHERE task_id = ?", (task_id,)
            ).fetchone()
        if not row:
            return None
        return {
            "task_id": row["task_id"],
            "context_id": row["context_id"],
            "release_key": row["release_key"],
            "state": row["state"],
            "result": json.loads(row["result_json"]) if row["result_json"] else None,
            "error_message": row["error_message"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    def get_last_release_state(self, release_key: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM release_history WHERE release_key = ?", (release_key,)
            ).fetchone()
        if not row:
            return None
        return {
            "release_key": row["release_key"],
            "last_verdict": row["last_verdict"],
            "open_blockers": json.loads(row["open_blockers_json"]),
            "updated_at": row["updated_at"],
        }

    def record_release_state(
        self,
        release_key: str,
        verdict: str,
        open_blockers: list[str],
    ) -> None:
        now = datetime.now(timezone.utc).isoformat()
        with self._lock, self._conn:
            self._conn.execute(
                """
                INSERT INTO release_history (release_key, last_verdict, open_blockers_json, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(release_key) DO UPDATE SET
                    last_verdict = excluded.last_verdict,
                    open_blockers_json = excluded.open_blockers_json,
                    updated_at = excluded.updated_at
                """,
                (release_key, verdict, json.dumps(open_blockers), now),
            )

    def get_follow_up(self, release_key: str, blocker_id: str) -> dict[str, str] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM follow_up_tasks WHERE release_key = ? AND blocker_id = ?",
                (release_key, blocker_id),
            ).fetchone()
        if not row:
            return None
        return {
            "created_issue_key": row["created_issue_key"],
            "created_issue_url": row["created_issue_url"],
            "owner": row["owner"],
        }

    def record_follow_up(
        self,
        release_key: str,
        blocker_id: str,
        created_issue_key: str,
        created_issue_url: str,
        owner: str,
    ) -> None:
        now = datetime.now(timezone.utc).isoformat()
        with self._lock, self._conn:
            self._conn.execute(
                """
                INSERT OR IGNORE INTO follow_up_tasks (
                    release_key, blocker_id, created_issue_key, created_issue_url, owner, created_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (release_key, blocker_id, created_issue_key, created_issue_url, owner, now),
            )

    def get_today_spend(self) -> float:
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        with self._lock:
            row = self._conn.execute(
                "SELECT amount_usd FROM daily_spend WHERE spend_date = ?", (today,)
            ).fetchone()
        return float(row["amount_usd"]) if row else 0.0

    def add_spend(self, amount_usd: float) -> float:
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        with self._lock, self._conn:
            self._conn.execute(
                """
                INSERT INTO daily_spend (spend_date, amount_usd) VALUES (?, ?)
                ON CONFLICT(spend_date) DO UPDATE SET
                    amount_usd = daily_spend.amount_usd + excluded.amount_usd
                """,
                (today, amount_usd),
            )
            row = self._conn.execute(
                "SELECT amount_usd FROM daily_spend WHERE spend_date = ?", (today,)
            ).fetchone()
        return float(row["amount_usd"]) if row else 0.0

    def record_audit(
        self,
        audit_id: str,
        release_key: str,
        verdict: str,
        invoking_user_hash: str,
        model_name: str,
        latency_ms: int,
    ) -> None:
        now = datetime.now(timezone.utc).isoformat()
        with self._lock, self._conn:
            self._conn.execute(
                """
                INSERT OR REPLACE INTO evaluation_audit (
                    audit_id, release_key, verdict, invoking_user_hash, model_name, latency_ms, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (audit_id, release_key, verdict, invoking_user_hash, model_name, latency_ms, now),
            )
