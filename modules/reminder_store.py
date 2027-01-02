"""SQLite persistence for confirmed reminders."""
from __future__ import annotations

import os
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS reminders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    draft_token TEXT NOT NULL UNIQUE,
    chat_id INTEGER NOT NULL,
    creator_id INTEGER NOT NULL,
    message_thread_id INTEGER,
    text TEXT NOT NULL,
    due_utc TEXT NOT NULL,
    created_at TEXT NOT NULL,
    sent_at TEXT,
    attempts INTEGER NOT NULL DEFAULT 0,
    next_attempt_at TEXT,
    failed_at TEXT,
    last_error TEXT
);
CREATE INDEX IF NOT EXISTS idx_reminders_open_due
    ON reminders(sent_at, failed_at, next_attempt_at, due_utc);
"""


def utc_text(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat(timespec="microseconds")


class ReminderStore:
    def __init__(self, path: Path | str):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.path.parent, 0o700)
        except OSError:
            pass
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(
            str(self.path),
            timeout=5.0,
            check_same_thread=False,
        )
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA busy_timeout = 5000")
        self._conn.execute("PRAGMA journal_mode = DELETE")
        self._conn.execute("PRAGMA synchronous = FULL")
        with self._conn:
            self._conn.executescript(SCHEMA)
        try:
            os.chmod(self.path, 0o600)
        except OSError:
            pass

    def add(self, draft, now: datetime | None = None) -> int | None:
        created_at = utc_text(now or datetime.now(timezone.utc))
        try:
            with self._lock, self._conn:
                cursor = self._conn.execute(
                    """
                    INSERT INTO reminders
                        (draft_token, chat_id, creator_id, message_thread_id,
                         text, due_utc, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        draft.token,
                        draft.chat_id,
                        draft.user_id,
                        draft.message_thread_id,
                        draft.text,
                        utc_text(draft.due_utc),
                        created_at,
                    ),
                )
                return int(cursor.lastrowid)
        except sqlite3.IntegrityError:
            return None

    def due(self, now: datetime) -> list[sqlite3.Row]:
        current = utc_text(now)
        with self._lock:
            return self._conn.execute(
                """
                SELECT * FROM reminders
                WHERE sent_at IS NULL
                  AND failed_at IS NULL
                  AND due_utc <= ?
                  AND (next_attempt_at IS NULL OR next_attempt_at <= ?)
                ORDER BY due_utc, id
                LIMIT 500
                """,
                (current, current),
            ).fetchall()

    def find_by_token(self, token: str) -> sqlite3.Row | None:
        with self._lock:
            return self._conn.execute(
                "SELECT * FROM reminders WHERE draft_token = ?", (token,)
            ).fetchone()

    def list_open(
        self,
        chat_id: int,
        thread_id: int | None,
        *,
        limit: int,
        offset: int,
    ) -> list[sqlite3.Row]:
        if thread_id is None:
            thread_sql = "message_thread_id IS NULL"
            params = (chat_id, int(limit), int(offset))
        else:
            thread_sql = "message_thread_id = ?"
            params = (chat_id, int(thread_id), int(limit), int(offset))
        with self._lock:
            return self._conn.execute(
                f"""
                SELECT * FROM reminders
                WHERE chat_id = ?
                  AND sent_at IS NULL
                  AND failed_at IS NULL
                  AND {thread_sql}
                ORDER BY due_utc, id
                LIMIT ? OFFSET ?
                """,
                params,
            ).fetchall()

    def count_open_for(self, chat_id: int, thread_id: int | None) -> int:
        if thread_id is None:
            thread_sql = "message_thread_id IS NULL"
            params = (chat_id,)
        else:
            thread_sql = "message_thread_id = ?"
            params = (chat_id, int(thread_id))
        with self._lock:
            row = self._conn.execute(
                f"""
                SELECT COUNT(*) AS count FROM reminders
                WHERE chat_id = ?
                  AND sent_at IS NULL
                  AND failed_at IS NULL
                  AND {thread_sql}
                """,
                params,
            ).fetchone()
            return int(row["count"])

    def delete_for(
        self,
        reminder_id: int,
        chat_id: int,
        creator_id: int,
        thread_id: int | None,
    ) -> bool:
        if thread_id is None:
            thread_sql = "message_thread_id IS NULL"
            params = (reminder_id, chat_id, creator_id)
        else:
            thread_sql = "message_thread_id = ?"
            params = (reminder_id, chat_id, creator_id, int(thread_id))
        with self._lock, self._conn:
            cursor = self._conn.execute(
                f"""
                DELETE FROM reminders
                WHERE id = ?
                  AND chat_id = ?
                  AND creator_id = ?
                  AND sent_at IS NULL
                  AND failed_at IS NULL
                  AND {thread_sql}
                """,
                params,
            )
            return cursor.rowcount > 0

    def purge_sent(self, cutoff: datetime) -> int:
        with self._lock, self._conn:
            cursor = self._conn.execute(
                """
                DELETE FROM reminders
                WHERE sent_at IS NOT NULL
                  AND sent_at <= ?
                """,
                (utc_text(cutoff),),
            )
            return int(cursor.rowcount)

    def mark_sent(self, reminder_id: int, now: datetime) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                """
                UPDATE reminders
                SET sent_at = ?, next_attempt_at = NULL, last_error = NULL
                WHERE id = ? AND sent_at IS NULL AND failed_at IS NULL
                """,
                (utc_text(now), reminder_id),
            )

    def mark_failed(self, reminder_id: int, now: datetime, error: str) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                """
                UPDATE reminders
                SET failed_at = ?, next_attempt_at = NULL, last_error = ?
                WHERE id = ? AND sent_at IS NULL AND failed_at IS NULL
                """,
                (utc_text(now), error, reminder_id),
            )

    def schedule_retry(
        self,
        reminder_id: int,
        next_attempt: datetime,
        error: str,
    ) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                """
                UPDATE reminders
                SET attempts = attempts + 1,
                    next_attempt_at = ?,
                    last_error = ?
                WHERE id = ? AND sent_at IS NULL AND failed_at IS NULL
                """,
                (utc_text(next_attempt), error, reminder_id),
            )

    def get(self, reminder_id: int) -> sqlite3.Row | None:
        with self._lock:
            return self._conn.execute(
                "SELECT * FROM reminders WHERE id = ?", (reminder_id,)
            ).fetchone()

    def count_open(self) -> int:
        with self._lock:
            row = self._conn.execute(
                """
                SELECT COUNT(*) AS count FROM reminders
                WHERE sent_at IS NULL AND failed_at IS NULL
                """
            ).fetchone()
            return int(row["count"])

    def close(self) -> None:
        with self._lock:
            self._conn.close()
