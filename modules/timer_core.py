"""Central timer draft and confirmation logic without transport or writes on suggestion."""
from __future__ import annotations

import logging
import secrets
import threading
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta, timezone as dt_timezone
from typing import TYPE_CHECKING, Any, Protocol

from modules.timer_time import (
    MAX_DAYS,
    TimerTimeError,
    absolute_due,
    parse_date,
    parse_time,
    relative_due,
)
from modules.timers_store import Timer, TimerDraft, TimerStore

if TYPE_CHECKING:
    from modules.timer_intent import TimeSuggestion

log = logging.getLogger("g4c_ctx.timer_core")

DEFAULT_DRAFT_TTL = timedelta(minutes=10)
DEFAULT_MAX_DRAFTS_PER_CHAT = 10
SUGGESTION_STATUSES = {"ok", "open", "invalid", "error"}


class TimerCoreError(RuntimeError):
    pass


class TimerPermissionError(TimerCoreError):
    pass


class TimerDraftError(TimerCoreError):
    pass


class TimeSuggester(Protocol):
    def suggest(self, text: str, now: datetime) -> "TimeSuggestion":
        ...


@dataclass(frozen=True)
class Draft:
    id: str
    chat_id: int
    creator_id: int
    text: str
    due_at: datetime | None
    created_at: datetime
    expires_at: datetime
    is_group: bool
    suggestion_status: str = ""
    suggestion_detail: str = ""

    @property
    def has_time(self) -> bool:
        return self.due_at is not None

    @property
    def status(self) -> str:
        return "pending" if self.has_time else "open"


class TimerCore:
    """Owns short-lived drafts and stores only explicitly confirmed timers."""

    def __init__(
        self,
        store: TimerStore,
        timezone,
        *,
        intent: TimeSuggester | None = None,
        allowed_user_ids=None,
        allowed_group_ids=None,
        draft_ttl: timedelta = DEFAULT_DRAFT_TTL,
        max_drafts_per_chat: int = DEFAULT_MAX_DRAFTS_PER_CHAT,
        clock=None,
    ):
        if not isinstance(draft_ttl, timedelta) or draft_ttl <= timedelta(0):
            raise ValueError("draft_ttl muss positiv sein.")
        if type(max_drafts_per_chat) is not int or max_drafts_per_chat < 1:
            raise ValueError("max_drafts_per_chat muss positiv sein.")
        self.store = store
        self.timezone = timezone
        self.intent = intent
        self.allowed_user_ids = (
            frozenset(allowed_user_ids) if allowed_user_ids is not None else None
        )
        self.allowed_group_ids = (
            frozenset(allowed_group_ids) if allowed_group_ids is not None else None
        )
        self.draft_ttl = draft_ttl
        self.max_drafts_per_chat = max_drafts_per_chat
        self._clock = clock or (lambda: datetime.now(timezone))
        self._lock = threading.RLock()
        self._drafts: dict[str, Draft] = {}

    @classmethod
    def from_config(cls, config, store: TimerStore, *, intent=None, **kwargs) -> "TimerCore":
        return cls(
            store,
            config.timezone,
            intent=intent,
            allowed_user_ids=config.allowed_user_ids,
            allowed_group_ids=config.allowed_group_ids,
            **kwargs,
        )

    def propose(
        self,
        *,
        chat_id: int,
        creator_id: int,
        text: str,
        now: datetime | None = None,
        is_group: bool = False,
    ) -> Draft:
        moment = self._now(now)
        self._authorize(chat_id, creator_id, is_group)
        if not isinstance(text, str) or not text.strip():
            raise TimerCoreError("Die Nachricht ist leer.")
        due_at = None
        suggestion_status = ""
        suggestion_detail = ""
        if self.intent is not None:
            (
                due_at,
                suggestion_status,
                suggestion_detail,
            ) = self._evaluate_suggestion(text, moment)
        draft = Draft(
            id=secrets.token_urlsafe(16),
            chat_id=chat_id,
            creator_id=creator_id,
            text=text,
            due_at=due_at,
            created_at=moment,
            expires_at=moment + self.draft_ttl,
            is_group=is_group,
            suggestion_status=suggestion_status,
            suggestion_detail=suggestion_detail,
        )
        with self._lock:
            self._prune_locked(moment)
            self._enforce_capacity_locked(chat_id)
            self._drafts[draft.id] = draft
        return draft

    def select_due(
        self,
        draft_id: str,
        *,
        chat_id: int,
        creator_id: int,
        due_at: datetime,
        now: datetime | None = None,
    ) -> Draft:
        moment = self._now(now)
        clean = self._coerce_due(due_at, moment)
        return self._select(draft_id, chat_id, creator_id, clean, moment)

    def select_local(
        self,
        draft_id: str,
        *,
        chat_id: int,
        creator_id: int,
        day: date,
        clock: time,
        now: datetime | None = None,
    ) -> Draft:
        moment = self._now(now)
        due_at = absolute_due(day, clock, self.timezone, moment)
        return self._select(draft_id, chat_id, creator_id, due_at, moment)

    def select_text(
        self,
        draft_id: str,
        *,
        chat_id: int,
        creator_id: int,
        date_text: str,
        time_text: str,
        now: datetime | None = None,
    ) -> Draft:
        moment = self._now(now)
        due_at = absolute_due(
            parse_date(date_text),
            parse_time(time_text),
            self.timezone,
            moment,
        )
        return self._select(draft_id, chat_id, creator_id, due_at, moment)

    def select_relative(
        self,
        draft_id: str,
        *,
        chat_id: int,
        creator_id: int,
        minutes: int,
        now: datetime | None = None,
    ) -> Draft:
        moment = self._now(now)
        due_at = relative_due(minutes, moment)
        return self._select(draft_id, chat_id, creator_id, due_at, moment)

    def confirm(
        self,
        draft_id: str,
        *,
        chat_id: int,
        creator_id: int,
        now: datetime | None = None,
    ) -> Timer:
        moment = self._now(now)
        with self._lock:
            draft = self._get_locked(draft_id, chat_id, creator_id, moment)
            self._authorize(draft.chat_id, draft.creator_id, draft.is_group)
            if draft.due_at is None:
                raise TimerDraftError("Für den Timer ist noch keine Zeit gewählt.")
            try:
                due_at = self._coerce_due(draft.due_at, moment)
            except TimerTimeError:
                self._drafts.pop(draft.id, None)
                raise
            timer = self.store.insert(
                TimerDraft(
                    chat_id=draft.chat_id,
                    creator_id=draft.creator_id,
                    text=draft.text,
                    due_at=due_at,
                )
            )
            self._drafts.pop(draft.id, None)
            return timer

    def cancel(
        self,
        draft_id: str,
        *,
        chat_id: int,
        creator_id: int,
        now: datetime | None = None,
    ) -> Draft:
        moment = self._now(now)
        with self._lock:
            draft = self._get_locked(draft_id, chat_id, creator_id, moment)
            del self._drafts[draft.id]
            return draft

    def list_drafts(
        self,
        *,
        chat_id: int,
        creator_id: int,
        now: datetime | None = None,
    ) -> list[Draft]:
        moment = self._now(now)
        with self._lock:
            self._prune_locked(moment)
            return [
                draft
                for draft in self._drafts.values()
                if draft.chat_id == chat_id and draft.creator_id == creator_id
            ]

    def clear_drafts(
        self,
        *,
        chat_id: int,
        creator_id: int,
        now: datetime | None = None,
    ) -> int:
        moment = self._now(now)
        self._authorize(chat_id, creator_id, chat_id != creator_id)
        with self._lock:
            self._prune_locked(moment)
            ids = [
                draft_id
                for draft_id, draft in self._drafts.items()
                if draft.chat_id == chat_id and draft.creator_id == creator_id
            ]
            for draft_id in ids:
                del self._drafts[draft_id]
            return len(ids)

    def _evaluate_suggestion(
        self, text: str, now: datetime
    ) -> tuple[datetime | None, str, str]:
        try:
            suggestion = self.intent.suggest(text, now)
        except Exception as exc:
            log.error("Zeitvorschlag fehlgeschlagen: %s", type(exc).__name__)
            return None, "error", type(exc).__name__
        raw_status = getattr(suggestion, "status", "")
        status = raw_status if raw_status in SUGGESTION_STATUSES else "invalid"
        detail = str(getattr(suggestion, "detail", "") or "")[:200]
        if status != "ok":
            return None, status, detail
        try:
            due_at = self._coerce_due(getattr(suggestion, "due_at", None), now)
        except TimerTimeError as exc:
            return None, "invalid", str(exc)
        return due_at, status, detail

    def _select(
        self,
        draft_id: str,
        chat_id: int,
        creator_id: int,
        due_at: datetime,
        now: datetime,
    ) -> Draft:
        with self._lock:
            draft = self._get_locked(draft_id, chat_id, creator_id, now)
            self._authorize(draft.chat_id, draft.creator_id, draft.is_group)
            updated = replace(draft, due_at=due_at)
            self._drafts[draft.id] = updated
            return updated

    def _get_locked(
        self,
        draft_id: str,
        chat_id: int,
        creator_id: int,
        now: datetime,
    ) -> Draft:
        self._prune_locked(now)
        draft = self._drafts.get(draft_id) if isinstance(draft_id, str) else None
        if draft is None:
            raise TimerDraftError("Der Entwurf ist unbekannt oder abgelaufen.")
        if draft.chat_id != chat_id or draft.creator_id != creator_id:
            raise TimerDraftError("Der Entwurf gehört zu einer anderen Unterhaltung.")
        return draft

    def _prune_locked(self, now: datetime) -> None:
        expired = [
            draft_id
            for draft_id, draft in self._drafts.items()
            if now >= draft.expires_at
        ]
        for draft_id in expired:
            del self._drafts[draft_id]

    def _enforce_capacity_locked(self, chat_id: int) -> None:
        same_chat = [
            draft
            for draft in self._drafts.values()
            if draft.chat_id == chat_id
        ]
        while len(same_chat) >= self.max_drafts_per_chat:
            oldest = min(same_chat, key=lambda draft: draft.created_at)
            del self._drafts[oldest.id]
            same_chat.remove(oldest)

    def _authorize(self, chat_id: int, creator_id: int, is_group: bool) -> None:
        self._require_id(chat_id, "chat_id")
        self._require_id(creator_id, "creator_id")
        if not isinstance(is_group, bool):
            raise TimerPermissionError("Der Chat-Typ ist ungültig.")
        if (
            self.allowed_user_ids is not None
            and creator_id not in self.allowed_user_ids
        ):
            raise TimerPermissionError("Der Absender ist nicht freigegeben.")
        if is_group:
            if (
                self.allowed_group_ids is not None
                and chat_id not in self.allowed_group_ids
            ):
                raise TimerPermissionError("Die Gruppe ist nicht freigegeben.")
        elif chat_id != creator_id:
            raise TimerPermissionError("Privater Chat und Absender passen nicht zusammen.")

    @staticmethod
    def _require_id(value: Any, label: str) -> None:
        if type(value) is not int or value == 0:
            raise TimerPermissionError(f"{label} ist ungültig.")

    @staticmethod
    def _coerce_due(value: Any, now: datetime) -> datetime:
        if (
            not isinstance(value, datetime)
            or value.tzinfo is None
            or value.utcoffset() is None
        ):
            raise TimerTimeError("Der Zeitpunkt ist ungültig.")
        due = value.astimezone(dt_timezone.utc)
        if due <= now:
            raise TimerTimeError("Dieser Zeitpunkt liegt in der Vergangenheit.")
        if due > now + timedelta(days=MAX_DAYS):
            raise TimerTimeError("Das Datum liegt außerhalb des zulässigen Bereichs.")
        return due

    def _now(self, now: datetime | None) -> datetime:
        value = self._clock() if now is None else now
        if (
            not isinstance(value, datetime)
            or value.tzinfo is None
            or value.utcoffset() is None
        ):
            raise TimerCoreError("Die aktuelle Zeit muss zeitzonenbewusst sein.")
        return value.astimezone(dt_timezone.utc)
