"""SQLite calendar persistence with scoped, atomic operations."""
from __future__ import annotations

import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import date, time
from pathlib import Path

from modules.context import SessionKey


@dataclass(frozen=True)
class CalendarEvent:
    id: int
    title: str
    start: date
    end: date | None
    time: time | None
    owner: str


@dataclass(frozen=True)
class CalendarDraft:
    title: str
    start: date
    end: date | None
    time: time | None
    owner: str


class StoreError(RuntimeError):
    pass


def scope_for(key: SessionKey) -> str:
    return f"{key.kind}:{key.scope_id}"


class CalendarStore:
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
                CREATE TABLE IF NOT EXISTS events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    scope TEXT NOT NULL,
                    owner TEXT NOT NULL DEFAULT '',
                    title TEXT NOT NULL,
                    date TEXT NOT NULL,
                    end_date TEXT,
                    time TEXT
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS events_scope_date "
                "ON events(scope, date)"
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

    def _event(self, row: sqlite3.Row) -> CalendarEvent:
        return CalendarEvent(
            id=row["id"],
            title=row["title"],
            start=date.fromisoformat(row["date"]),
            end=date.fromisoformat(row["end_date"]) if row["end_date"] else None,
            time=time.fromisoformat(row["time"]) if row["time"] else None,
            owner=row["owner"] or "",
        )

    def all(self, scope: str) -> list[CalendarEvent]:
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT id, owner, title, date, end_date, time "
                "FROM events WHERE scope=? ORDER BY date, time, id",
                (scope,),
            ).fetchall()
        return [self._event(row) for row in rows]

    def context(self, scope: str, today: date) -> list[CalendarEvent]:
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT id, owner, title, date, end_date, time "
                "FROM events WHERE scope=? "
                "AND (date >= ? OR COALESCE(end_date, date) >= ?) "
                "ORDER BY date, time, id",
                (scope, today.isoformat(), today.isoformat()),
            ).fetchall()
        return [self._event(row) for row in rows]

    def between(self, scope: str, start: date, end: date) -> list[CalendarEvent]:
        with closing(self._connect()) as conn:
            rows = conn.execute(
                "SELECT id, owner, title, date, end_date, time "
                "FROM events WHERE scope=? AND date <= ? "
                "AND COALESCE(end_date, date) >= ? "
                "ORDER BY date, time, id",
                (scope, end.isoformat(), start.isoformat()),
            ).fetchall()
        return [self._event(row) for row in rows]

    def insert_many(
        self, scope: str, drafts: list[CalendarDraft]
    ) -> list[CalendarEvent]:
        if not drafts:
            return []
        saved: list[CalendarEvent] = []
        with closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                for draft in drafts:
                    cursor = conn.execute(
                        "INSERT INTO events(scope, owner, title, date, end_date, time) "
                        "VALUES(?, ?, ?, ?, ?, ?)",
                        (
                            scope,
                            draft.owner,
                            draft.title,
                            draft.start.isoformat(),
                            draft.end.isoformat() if draft.end else None,
                            draft.time.strftime("%H:%M") if draft.time else None,
                        ),
                    )
                    saved.append(
                        CalendarEvent(
                            id=int(cursor.lastrowid),
                            title=draft.title,
                            start=draft.start,
                            end=draft.end,
                            time=draft.time,
                            owner=draft.owner,
                        )
                    )
                conn.commit()
            except Exception:
                conn.rollback()
                raise
        return saved

    def replace_many(
        self, scope: str, events: list[CalendarEvent]
    ) -> list[CalendarEvent]:
        if not events:
            return []
        with closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                for event in events:
                    cursor = conn.execute(
                        "UPDATE events SET owner=?, title=?, date=?, end_date=?, time=? "
                        "WHERE id=? AND scope=?",
                        (
                            event.owner,
                            event.title,
                            event.start.isoformat(),
                            event.end.isoformat() if event.end else None,
                            event.time.strftime("%H:%M") if event.time else None,
                            event.id,
                            scope,
                        ),
                    )
                    if cursor.rowcount != 1:
                        raise StoreError("Der Termin wurde nicht gefunden.")
                conn.commit()
            except Exception:
                conn.rollback()
                raise
        return events

    def delete_many(self, scope: str, ids: list[int]) -> list[CalendarEvent]:
        if not ids:
            return []
        placeholders = ",".join("?" for _ in ids)
        with closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                rows = conn.execute(
                    "SELECT id, owner, title, date, end_date, time FROM events "
                    f"WHERE scope=? AND id IN ({placeholders})",
                    (scope, *ids),
                ).fetchall()
                if len(rows) != len(set(ids)):
                    raise StoreError("Ein Termin wurde nicht gefunden.")
                cursor = conn.execute(
                    f"DELETE FROM events WHERE scope=? AND id IN ({placeholders})",
                    (scope, *ids),
                )
                if cursor.rowcount != len(ids):
                    raise StoreError("Ein Termin wurde nicht gefunden.")
                conn.commit()
            except Exception:
                conn.rollback()
                raise
        return [self._event(row) for row in rows]
