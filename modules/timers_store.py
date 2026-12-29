"""SQLite persistence for one-shot timers."""
from __future__ import annotations

import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from modules.timer_time import parse_utc_text, utc_text


@dataclass(frozen=True)
class Timer:
    id: int
    chat_id: int
    creator_id: int
    text: str
    due_at: datetime
    sent_at: datetime | None


@dataclass(frozen=True)
class TimerDraft:
    chat_id: int
    creator_id: int
    text: str
    due_at: datetime


class StoreError(RuntimeError):
    pass


class TimerStore:
    def __init__(self, path: Path | str):
        self.path = Path(path).expanduser()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            self.path.parent.chmod(0o700)
        except OSError:
            pass
        with closing(self._connect()) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS timers (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    chat_id INTEGER NOT NULL,
                    creator_id INTEGER NOT NULL,
                    text TEXT NOT NULL,
                    due_at TEXT NOT NULL,
                    sent_at TEXT
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS timers_due "
                "ON timers(sent_at, due_at)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS timers_chat "
                "ON timers(chat_id, sent_at, due_at)"
            )
            conn.commit()
        try:
            self.path.chmod(0o600)
        except OSError:
            pass

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=10)
        conn.row_factory = sqlite3.Row
        return conn

    def _timer(self, row: sqlite3.Row) -> Timer:
        return Timer(
            id=row["id"],
            chat_id=row["chat_id"],
            creator_id=row["creator_id"],
            text=row["text"],
            due_at=parse_utc_text(row["due_at"]),
            sent_at=parse_utc_text(row["sent_at"]) if row["sent_at"] else None,
        )

    def open_for_chat(self, chat_id: int, limit: int | None = None) -> list[Timer]:
        sql = (
            "SELECT id, chat_id, creator_id, text, due_at, sent_at "
            "FROM timers WHERE chat_id=? AND sent_at IS NULL "
            "ORDER BY due_at, id"
        )
        params: list[object] = [chat_id]
        if limit is not None:
            sql += " LIMIT ?"
            params.append(limit)
        with closing(self._connect()) as conn:
            rows = conn.execute(sql, params).fetchall()
        return [self._timer(row) for row in rows]

    def open_between(self, chat_id: int, start: datetime, end: datetime) -> list[Timer]:
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT id, chat_id, creator_id, text, due_at, sent_at "
                "FROM timers WHERE chat_id=? AND sent_at IS NULL "
                "AND due_at>=? AND due_at<? ORDER BY due_at, id",
                (chat_id, utc_text(start), utc_text(end)),
            ).fetchall()
        return [self._timer(row) for row in rows]

    def count_open(self, chat_id: int) -> int:
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT count(*) AS n FROM timers WHERE chat_id=? AND sent_at IS NULL",
                (chat_id,),
            ).fetchone()
        return int(row["n"])

    def get(self, chat_id: int, timer_id: int) -> Timer | None:
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT id, chat_id, creator_id, text, due_at, sent_at "
                "FROM timers WHERE id=? AND chat_id=?",
                (timer_id, chat_id),
            ).fetchone()
        return self._timer(row) if row else None

    def get_open(self, chat_id: int, timer_id: int) -> Timer | None:
        with closing(self._connect()) as conn:
            row = conn.execute(
                "SELECT id, chat_id, creator_id, text, due_at, sent_at "
                "FROM timers WHERE id=? AND chat_id=? AND sent_at IS NULL",
                (timer_id, chat_id),
            ).fetchone()
        return self._timer(row) if row else None

    def due(self, now: datetime, limit: int = 50) -> list[Timer]:
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT id, chat_id, creator_id, text, due_at, sent_at "
                "FROM timers WHERE sent_at IS NULL AND due_at<=? "
                "ORDER BY due_at, id LIMIT ?",
                (utc_text(now), limit),
            ).fetchall()
        return [self._timer(row) for row in rows]

    def insert(self, draft: TimerDraft) -> Timer:
        with closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                cursor = conn.execute(
                    "INSERT INTO timers(chat_id, creator_id, text, due_at) "
                    "VALUES(?, ?, ?, ?)",
                    (
                        draft.chat_id,
                        draft.creator_id,
                        draft.text,
                        utc_text(draft.due_at),
                    ),
                )
                conn.commit()
            except Exception:
                conn.rollback()
                raise
        return Timer(
            id=int(cursor.lastrowid),
            chat_id=draft.chat_id,
            creator_id=draft.creator_id,
            text=draft.text,
            due_at=draft.due_at,
            sent_at=None,
        )

    def update_if_unchanged(
        self,
        chat_id: int,
        timer_id: int,
        expected_text: str,
        expected_due: datetime,
        text: str,
        due_at: datetime,
    ) -> Timer | None:
        with closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                cursor = conn.execute(
                    "UPDATE timers SET text=?, due_at=? "
                    "WHERE id=? AND chat_id=? AND sent_at IS NULL "
                    "AND text=? AND due_at=?",
                    (
                        text,
                        utc_text(due_at),
                        timer_id,
                        chat_id,
                        expected_text,
                        utc_text(expected_due),
                    ),
                )
                if cursor.rowcount != 1:
                    conn.rollback()
                    return None
                row = conn.execute(
                    "SELECT id, chat_id, creator_id, text, due_at, sent_at "
                    "FROM timers WHERE id=? AND chat_id=?",
                    (timer_id, chat_id),
                ).fetchone()
                conn.commit()
            except Exception:
                conn.rollback()
                raise
        return self._timer(row)

    def delete_if_unchanged(
        self,
        chat_id: int,
        timer_id: int,
        expected_text: str,
        expected_due: datetime,
    ) -> Timer | None:
        with closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                row = conn.execute(
                    "SELECT id, chat_id, creator_id, text, due_at, sent_at "
                    "FROM timers WHERE id=? AND chat_id=? AND sent_at IS NULL "
                    "AND text=? AND due_at=?",
                    (
                        timer_id,
                        chat_id,
                        expected_text,
                        utc_text(expected_due),
                    ),
                ).fetchone()
                if row is None:
                    conn.rollback()
                    return None
                cursor = conn.execute(
                    "DELETE FROM timers WHERE id=? AND chat_id=? "
                    "AND sent_at IS NULL AND text=? AND due_at=?",
                    (
                        timer_id,
                        chat_id,
                        expected_text,
                        utc_text(expected_due),
                    ),
                )
                if cursor.rowcount != 1:
                    conn.rollback()
                    return None
                conn.commit()
            except Exception:
                conn.rollback()
                raise
        return self._timer(row)

    def mark_sent(
        self,
        chat_id: int,
        timer_id: int,
        due_at: datetime,
        text: str,
        sent_at: datetime,
    ) -> bool:
        with closing(self._connect()) as conn:
            cursor = conn.execute(
                "UPDATE timers SET sent_at=? "
                "WHERE id=? AND chat_id=? AND sent_at IS NULL "
                "AND due_at=? AND text=?",
                (
                    utc_text(sent_at),
                    timer_id,
                    chat_id,
                    utc_text(due_at),
                    text,
                ),
            )
            conn.commit()
            return cursor.rowcount == 1
