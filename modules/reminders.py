"""Short-lived reminder drafts and the in-process delivery scheduler."""
from __future__ import annotations

import asyncio
import logging
import secrets
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from telegram.error import BadRequest, Forbidden, InvalidToken, RetryAfter

from modules.config import Config
from modules.reminder_store import ReminderStore

log = logging.getLogger("g4c_ctx.reminders")
ZONE = ZoneInfo("Europe/Berlin")
DRAFT_TTL = timedelta(minutes=10)
MAX_DRAFTS = 64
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

    def create(
        self,
        *,
        chat_id: int,
        user_id: int,
        message_thread_id: int | None,
        source_message_id: int,
        text: str,
        due_utc: datetime,
        now: datetime | None = None,
    ) -> ReminderDraft:
        current = now or datetime.now(timezone.utc)
        if due_utc <= current:
            raise ValueError("Zeitpunkt liegt in der Vergangenheit.")
        with self._lock:
            self._purge(current)
            while len(self._drafts) >= self.max_drafts:
                self._drafts.pop(next(iter(self._drafts)))
            token = secrets.token_urlsafe(16)
            while token in self._drafts:
                token = secrets.token_urlsafe(16)
            expires = min(current + self.ttl, due_utc)
            draft = ReminderDraft(
                token=token,
                chat_id=chat_id,
                user_id=user_id,
                message_thread_id=message_thread_id,
                source_message_id=source_message_id,
                text=text,
                due_utc=due_utc,
                expires_at=expires,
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

    def mark_previewed(self, token: str, now: datetime | None = None) -> ReminderDraft | None:
        current = now or datetime.now(timezone.utc)
        with self._lock:
            self._purge(current)
            draft = self._drafts.get(token)
            if draft is not None and draft.status == "offered":
                draft.status = "previewed"
            return draft

    def claim_confirm(self, token: str, now: datetime | None = None) -> ReminderDraft | None:
        current = now or datetime.now(timezone.utc)
        with self._lock:
            self._purge(current)
            draft = self._drafts.get(token)
            if draft is None or draft.status != "previewed":
                return None
            draft.status = "confirming"
            return draft

    def release_confirm(self, token: str) -> None:
        with self._lock:
            draft = self._drafts.get(token)
            if draft is not None and draft.status == "confirming":
                draft.status = "previewed"

    def remove(self, token: str) -> ReminderDraft | None:
        with self._lock:
            return self._drafts.pop(token, None)

    def remove_for(self, chat_id: int, user_id: int) -> int:
        with self._lock:
            tokens = [
                token
                for token, draft in self._drafts.items()
                if draft.chat_id == chat_id and draft.user_id == user_id
            ]
            for token in tokens:
                self._drafts.pop(token, None)
            return len(tokens)

    def count(self, now: datetime | None = None) -> int:
        current = now or datetime.now(timezone.utc)
        with self._lock:
            self._purge(current)
            return len(self._drafts)


def callback_create(token: str) -> str:
    return f"{CALLBACK_PREFIX}:c:{token}"


def callback_confirm(token: str) -> str:
    return f"{CALLBACK_PREFIX}:y:{token}"


def callback_cancel(token: str) -> str:
    return f"{CALLBACK_PREFIX}:n:{token}"


def parse_callback(data: str) -> tuple[str, str] | None:
    parts = (data or "").split(":")
    if len(parts) != 3 or parts[0] != CALLBACK_PREFIX or not parts[2]:
        return None
    action = {"c": "create", "y": "confirm", "n": "cancel"}.get(parts[1])
    if action is None:
        return None
    return action, parts[2]


def offer_label(due_utc: datetime, now: datetime) -> str:
    local = due_utc.astimezone(ZONE)
    today = now.astimezone(ZONE).date()
    if local.date() == today:
        prefix = "Heute"
    elif local.date() == today + timedelta(days=1):
        prefix = "Morgen"
    else:
        return f"⏰ {local:%d.%m.} · {local:%H:%M} erinnern"
    return f"⏰ {prefix} um {local:%H:%M} erinnern"


def preview_text(draft: ReminderDraft, *, group: bool) -> str:
    local = draft.due_utc.astimezone(ZONE)
    text = (
        "⏰ Erinnerung erstellen\n"
        f"{WEEKDAYS[local.weekday()]}, {local:%d.%m.%Y}\n"
        f"{local:%H:%M} Uhr\n"
        f"„{draft.text}“"
    )
    if group:
        text += "\n\nDiese Erinnerung wird später in dieser Gruppe zugestellt."
    return text


def success_text(due_utc: datetime, *, group: bool) -> str:
    local = due_utc.astimezone(ZONE)
    text = f"✅ Erinnerung gespeichert\n{local:%d.%m.%Y} · {local:%H:%M} Uhr"
    if group:
        text += "\n\nDie Erinnerung wird hier in der Gruppe zugestellt."
    return text


def cancel_text() -> str:
    return "Verworfen. Es wurde nichts gespeichert."


def delivery_text(text: str) -> str:
    return f"⏰ Erinnerung\n\n„{text}“"


def delivery_authorized(row, config: Config) -> bool:
    chat_id = int(row["chat_id"])
    creator_id = int(row["creator_id"])
    if creator_id not in config.allowed_user_ids:
        return False
    if chat_id < 0:
        return chat_id in config.allowed_group_ids
    return chat_id == creator_id and chat_id in config.allowed_user_ids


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

    def stop(self) -> None:
        self._stop.set()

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
        rows = await asyncio.to_thread(self.store.due, current)
        for row in rows:
            try:
                await self._deliver_one(row, current)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.error("Erinnerungszustellung fehlgeschlagen: %s", type(exc).__name__)

    async def _deliver_one(self, row, now: datetime) -> None:
        reminder_id = int(row["id"])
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
        try:
            await self.bot.send_message(**kwargs)
        except RetryAfter as exc:
            delay = exc.retry_after
            if hasattr(delay, "total_seconds"):
                delay = delay.total_seconds()
            await asyncio.to_thread(
                self.store.schedule_retry,
                reminder_id,
                now + timedelta(seconds=float(delay)),
                "retry_after",
            )
        except (Forbidden, BadRequest, InvalidToken) as exc:
            await asyncio.to_thread(
                self.store.mark_failed, reminder_id, now, type(exc).__name__
            )
        except Exception as exc:
            attempts = int(row["attempts"]) + 1
            if attempts >= 5:
                await asyncio.to_thread(
                    self.store.mark_failed, reminder_id, now, type(exc).__name__
                )
            else:
                delay = min(2 ** attempts, 300)
                await asyncio.to_thread(
                    self.store.schedule_retry,
                    reminder_id,
                    now + timedelta(seconds=delay),
                    type(exc).__name__,
                )
        else:
            await asyncio.to_thread(self.store.mark_sent, reminder_id, now)
