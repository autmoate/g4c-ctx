"""Short-lived reminder drafts and the in-process delivery scheduler."""
from __future__ import annotations

import asyncio
import logging
import secrets
import threading
import time
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from weakref import WeakValueDictionary
from zoneinfo import ZoneInfo

from telegram.error import BadRequest, Forbidden, InvalidToken, RetryAfter

from modules.config import Config
from modules.reminder_store import ReminderStore

log = logging.getLogger("g4c_ctx.reminders")
ZONE = ZoneInfo("Europe/Berlin")
DRAFT_TTL = timedelta(minutes=10)
MAX_DRAFTS = 64
MAX_TEXT = 800
WEEKDAYS = (
    "Montag",
    "Dienstag",
    "Mittwoch",
    "Donnerstag",
    "Freitag",
    "Samstag",
    "Sonntag",
)
CALLBACK_PREFIX = "r"
MAX_BACKOFF_SECONDS = 300
RETENTION = timedelta(days=7)
CLEANUP_INTERVAL = 3600.0
OVERVIEW_PAGE_SIZE = 6


@dataclass
class ReminderDraft:
    token: str
    chat_id: int
    user_id: int
    message_thread_id: int | None
    source_message_id: int
    text: str
    due_utc: datetime
    expires_at: datetime
    answer_text: str = ""
    offer_message_id: int | None = None
    status: str = "offered"


class ReminderDrafts:
    def __init__(
        self,
        *,
        max_drafts: int = MAX_DRAFTS,
        ttl: timedelta = DRAFT_TTL,
    ):
        self.max_drafts = int(max_drafts)
        self.ttl = ttl
        self._drafts: dict[str, ReminderDraft] = {}
        self._lock = threading.RLock()

    def _purge(self, now: datetime) -> None:
        expired = [
            token
            for token, draft in self._drafts.items()
            if draft.expires_at <= now
        ]
        for token in expired:
            self._drafts.pop(token, None)

    def _new_token(self) -> str:
        token = secrets.token_urlsafe(16)
        while token in self._drafts:
            token = secrets.token_urlsafe(16)
        return token

    def create(
        self,
        *,
        chat_id: int,
        user_id: int,
        message_thread_id: int | None,
        source_message_id: int,
        text: str,
        due_utc: datetime,
        answer_text: str = "",
        now: datetime | None = None,
    ) -> ReminderDraft:
        current = now or datetime.now(timezone.utc)
        if due_utc <= current:
            raise ValueError("Zeitpunkt liegt in der Vergangenheit.")
        clean = (text or "").strip()
        if not clean:
            raise ValueError("Erinnerungstext ist leer.")
        if len(clean) > MAX_TEXT:
            raise ValueError("Erinnerungstext ist zu lang.")
        with self._lock:
            self._purge(current)
            while len(self._drafts) >= self.max_drafts:
                self._drafts.pop(next(iter(self._drafts)))
            token = self._new_token()
            expires = min(current + self.ttl, due_utc)
            draft = ReminderDraft(
                token=token,
                chat_id=chat_id,
                user_id=user_id,
                message_thread_id=message_thread_id,
                source_message_id=source_message_id,
                text=clean,
                due_utc=due_utc,
                expires_at=expires,
                answer_text=answer_text,
            )
            self._drafts[token] = draft
            return draft

    def attach_offer(self, token: str, message_id: int) -> None:
        with self._lock:
            draft = self._drafts.get(token)
            if draft is not None:
                draft.offer_message_id = int(message_id)

    def get(self, token: str, now: datetime | None = None) -> ReminderDraft | None:
        current = now or datetime.now(timezone.utc)
        with self._lock:
            self._purge(current)
            return self._drafts.get(token)

    def mark_editing(self, token: str, now: datetime | None = None) -> ReminderDraft | None:
        current = now or datetime.now(timezone.utc)
        with self._lock:
            self._purge(current)
            draft = self._drafts.get(token)
            if draft is None or draft.status != "offered":
                return None
            draft.status = "editing"
            return draft

    def update_text(
        self,
        token: str,
        text: str,
        now: datetime | None = None,
    ) -> ReminderDraft | None:
        current = now or datetime.now(timezone.utc)
        clean = (text or "").strip()
        if not clean or len(clean) > MAX_TEXT:
            return None
        with self._lock:
            self._purge(current)
            draft = self._drafts.get(token)
            if draft is None or draft.status != "editing":
                return None
            # A delayed click on the original text must not confirm an edit.
            updated = replace(draft, token=self._new_token(), text=clean, status="offered")
            del self._drafts[token]
            self._drafts[updated.token] = updated
            return updated

    def claim_confirm(self, token: str, now: datetime | None = None) -> ReminderDraft | None:
        current = now or datetime.now(timezone.utc)
        with self._lock:
            self._purge(current)
            draft = self._drafts.get(token)
            if draft is None or draft.status != "offered":
                return None
            draft.status = "confirming"
            return draft

    def release_confirm(self, token: str) -> None:
        with self._lock:
            draft = self._drafts.get(token)
            if draft is not None and draft.status == "confirming":
                draft.status = "offered"

    def find_editing(
        self,
        *,
        chat_id: int,
        user_id: int,
        message_thread_id: int | None,
        reply_to_message_id: int,
        now: datetime | None = None,
    ) -> ReminderDraft | None:
        current = now or datetime.now(timezone.utc)
        with self._lock:
            self._purge(current)
            for draft in self._drafts.values():
                if (
                    draft.status == "editing"
                    and draft.chat_id == chat_id
                    and draft.user_id == user_id
                    and draft.message_thread_id == message_thread_id
                    and draft.offer_message_id == reply_to_message_id
                ):
                    return draft
            return None

    def remove(self, token: str) -> ReminderDraft | None:
        with self._lock:
            return self._drafts.pop(token, None)

    def remove_for(
        self, chat_id: int, user_id: int, thread_id: int | None = None
    ) -> int:
        with self._lock:
            tokens = [
                token
                for token, draft in self._drafts.items()
                if draft.chat_id == chat_id
                and draft.user_id == user_id
                and draft.message_thread_id == thread_id
            ]
            for token in tokens:
                self._drafts.pop(token, None)
            return len(tokens)

    def count(self, now: datetime | None = None) -> int:
        current = now or datetime.now(timezone.utc)
        with self._lock:
            self._purge(current)
            return len(self._drafts)


def callback_save(token: str) -> str:
    return f"{CALLBACK_PREFIX}:s:{token}"


def callback_edit(token: str) -> str:
    return f"{CALLBACK_PREFIX}:e:{token}"


def callback_cancel(token: str) -> str:
    return f"{CALLBACK_PREFIX}:n:{token}"


def callback_list(page: int) -> str:
    return f"{CALLBACK_PREFIX}:l:{int(page)}"


def callback_delete(reminder_id: int) -> str:
    return f"{CALLBACK_PREFIX}:d:{int(reminder_id)}"


def callback_delete_confirm(reminder_id: int) -> str:
    return f"{CALLBACK_PREFIX}:x:{int(reminder_id)}"


def callback_delete_cancel(reminder_id: int) -> str:
    return f"{CALLBACK_PREFIX}:b:{int(reminder_id)}"


def parse_callback(data: str) -> tuple[str, str] | None:
    if not isinstance(data, str):
        return None
    parts = data.split(":")
    if len(parts) != 3 or parts[0] != CALLBACK_PREFIX or not parts[2]:
        return None
    action = {
        "s": "save",
        "e": "edit",
        "n": "cancel",
        "l": "list",
        "d": "delete",
        "x": "delete_confirm",
        "b": "delete_cancel",
        "c": "legacy",
        "y": "legacy",
    }.get(parts[1])
    if action is None:
        return None
    value = parts[2]
    if action in {"list", "delete", "delete_confirm", "delete_cancel"}:
        if not value.isascii() or not value.isdigit() or len(value) > 19:
            return None
        if int(value) > 2**63 - 1:
            return None
    elif len(value) > 48:
        return None
    return action, value


def _local_text(due_utc: datetime) -> str:
    local = due_utc.astimezone(ZONE)
    return f"{WEEKDAYS[local.weekday()]}, {local:%d.%m.%Y} · {local:%H:%M} Uhr"


def offer_label(due_utc: datetime, now: datetime) -> str:
    local = due_utc.astimezone(ZONE)
    today = now.astimezone(ZONE).date()
    if local.date() == today:
        prefix = "Heute"
    elif local.date() == today + timedelta(days=1):
        prefix = "Morgen"
    else:
        return f"⏰ {local:%d.%m.%Y} · {local:%H:%M} Uhr"
    return f"⏰ {prefix}, {local:%H:%M} Uhr"


def preview_text(draft: ReminderDraft, *, group: bool) -> str:
    local = draft.due_utc.astimezone(ZONE)
    text = (
        f"⏰ {WEEKDAYS[local.weekday()]}, {local:%d.%m.%Y} · {local:%H:%M} Uhr\n"
        f"„{draft.text}“\n\n"
        "Noch nicht gespeichert."
    )
    if group:
        text += "\nDiese Erinnerung wird hier in der Gruppe zugestellt."
    return text


def offer_text(draft: ReminderDraft, *, group: bool) -> str:
    answer = (draft.answer_text or "").strip()
    preview = preview_text(draft, group=group)
    return f"{answer}\n\n{preview}" if answer else preview


def success_text(due_utc: datetime, text: str, *, group: bool) -> str:
    value = f"✅ Erinnerung gespeichert\n{_local_text(due_utc)}\n{text}"
    if group:
        value += "\n\nDie Erinnerung wird hier in der Gruppe zugestellt."
    return value


def cancel_text() -> str:
    return "Erinnerung verworfen. Es wurde nichts gespeichert."


def expired_text() -> str:
    return "Angebot abgelaufen oder bereits bearbeitet. Prüfe /erinnerungen."


def failed_text() -> str:
    return "Speicherung fehlgeschlagen. Es wurde nichts gespeichert."


def deleted_text() -> str:
    return "Erinnerung gelöscht."


def delivery_text(text: str) -> str:
    return f"⏰ Erinnerung\n\n{text}"


def delete_preview_text(row, *, group: bool) -> str:
    due = datetime.fromisoformat(str(row["due_utc"]))
    text = (
        "Erinnerung löschen?\n"
        f"{_local_text(due)}\n"
        f"„{row['text']}“"
    )
    if group:
        text += "\n\nDiese Erinnerung gehört zu dieser Gruppe."
    return text


def _short(text: str, limit: int = 60) -> str:
    clean = " ".join(str(text or "").split())
    if len(clean) <= limit:
        return clean
    return clean[: limit - 1].rstrip() + "…"


def _overview_day(local: datetime, today) -> str:
    if local.date() == today:
        return "Heute"
    if local.date() == today + timedelta(days=1):
        return "Morgen"
    return f"{WEEKDAYS[local.weekday()]}, {local:%d.%m.%Y}"


def overview_text(
    rows,
    *,
    now: datetime,
    group: bool,
    creator_labels: dict[int, str] | None = None,
    page: int = 1,
    total: int | None = None,
) -> str:
    if not rows:
        return "🔔 Offene Erinnerungen\n\nKeine offenen Erinnerungen."
    labels = creator_labels or {}
    today = now.astimezone(ZONE).date()
    lines = ["🔔 Offene Erinnerungen", ""]
    for row in rows:
        due = datetime.fromisoformat(str(row["due_utc"]))
        local = due.astimezone(ZONE)
        line = f"{_overview_day(local, today)} {local:%H:%M} · {_short(row['text'])}"
        if due <= now:
            line += " · überfällig"
        if group:
            label = labels.get(int(row["creator_id"])) or "Teilnehmer"
            line += f" · von {label}"
        lines.append(line)
    count = len(rows) if total is None else int(total)
    pages = max(1, (count + OVERVIEW_PAGE_SIZE - 1) // OVERVIEW_PAGE_SIZE)
    if pages > 1:
        lines.extend(["", f"Seite {page}/{pages}"])
    return "\n".join(lines)


def delivery_authorized(row, config: Config) -> bool:
    chat_id = int(row["chat_id"])
    creator_id = int(row["creator_id"])
    if creator_id not in config.allowed_user_ids:
        return False
    if chat_id < 0:
        return chat_id in config.allowed_group_ids
    return chat_id == creator_id and chat_id in config.allowed_user_ids


def _retry_after_seconds(value) -> float:
    if hasattr(value, "total_seconds"):
        value = value.total_seconds()
    try:
        return max(0.0, float(value))
    except (TypeError, ValueError):
        return 1.0


class ReminderScheduler:
    def __init__(
        self,
        bot,
        store: ReminderStore,
        config: Config,
        *,
        interval: float = 15.0,
    ):
        self.bot = bot
        self.store = store
        self.config = config
        self.interval = float(interval)
        self._stop = asyncio.Event()
        # Active senders and waiters retain the lock. Finished rows need no cache.
        self._locks: WeakValueDictionary[int, asyncio.Lock] = WeakValueDictionary()
        self._global_backoff_until: datetime | None = None
        self._last_cleanup: datetime | None = None

    def stop(self) -> None:
        self._stop.set()

    def _lock_for(self, reminder_id: int) -> asyncio.Lock:
        lock = self._locks.get(reminder_id)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[reminder_id] = lock
        return lock

    async def delete_reminder(
        self,
        reminder_id: int,
        chat_id: int,
        creator_id: int,
        thread_id: int | None,
    ) -> bool:
        async with self._lock_for(reminder_id):
            return await asyncio.to_thread(
                self.store.delete_for,
                reminder_id,
                chat_id,
                creator_id,
                thread_id,
            )

    async def run(self) -> None:
        while not self._stop.is_set():
            try:
                await self.run_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.error("Scheduler-Lauf fehlgeschlagen: %s", type(exc).__name__)
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=self.interval)
            except asyncio.TimeoutError:
                pass

    async def run_once(self, now: datetime | None = None) -> None:
        current = now or datetime.now(timezone.utc)
        if self._global_backoff_until is not None and current < self._global_backoff_until:
            return
        rows = await asyncio.to_thread(self.store.due, current)
        for row in rows:
            try:
                await self._deliver_one(row, current)
            except asyncio.CancelledError:
                raise
            except InvalidToken:
                self._global_backoff_until = current + timedelta(seconds=MAX_BACKOFF_SECONDS)
                log.error("Globaler Telegram-Authentifizierungsfehler; Versand pausiert")
                break
            except Exception as exc:
                log.error("Erinnerungszustellung fehlgeschlagen: %s", type(exc).__name__)
        await self._cleanup(current)

    async def _cleanup(self, now: datetime) -> None:
        if (
            self._last_cleanup is not None
            and (now - self._last_cleanup).total_seconds() < CLEANUP_INTERVAL
        ):
            return
        self._last_cleanup = now
        await asyncio.to_thread(self.store.purge_sent, now - RETENTION)

    async def _deliver_one(self, row, now: datetime) -> None:
        reminder_id = int(row["id"])
        async with self._lock_for(reminder_id):
            row = await asyncio.to_thread(self.store.get, reminder_id)
            if row is None or row["sent_at"] is not None or row["failed_at"] is not None:
                return
            if not delivery_authorized(row, self.config):
                await asyncio.to_thread(
                    self.store.mark_failed, reminder_id, now, "not_authorized"
                )
                return
            kwargs = {
                "chat_id": int(row["chat_id"]),
                "text": delivery_text(str(row["text"])),
            }
            thread_id = row["message_thread_id"]
            if thread_id is not None:
                kwargs["message_thread_id"] = int(thread_id)
            started = time.monotonic()
            try:
                await self.bot.send_message(**kwargs)
            except RetryAfter as exc:
                error_at = now + timedelta(seconds=max(0.0, time.monotonic() - started))
                delay = _retry_after_seconds(exc.retry_after)
                await asyncio.to_thread(
                    self.store.schedule_retry,
                    reminder_id,
                    error_at + timedelta(seconds=delay),
                    "retry_after",
                )
            except (Forbidden, BadRequest) as exc:
                await asyncio.to_thread(
                    self.store.mark_failed, reminder_id, now, type(exc).__name__
                )
            except InvalidToken:
                raise
            except Exception as exc:
                error_at = now + timedelta(seconds=max(0.0, time.monotonic() - started))
                attempts = int(row["attempts"]) + 1
                delay = min(2 ** min(attempts, 20), MAX_BACKOFF_SECONDS)
                await asyncio.to_thread(
                    self.store.schedule_retry,
                    reminder_id,
                    error_at + timedelta(seconds=delay),
                    type(exc).__name__,
                )
            else:
                sent_at = now + timedelta(seconds=max(0.0, time.monotonic() - started))
                await asyncio.to_thread(self.store.mark_sent, reminder_id, sent_at)
