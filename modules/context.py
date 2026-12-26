"""Per-user/group conversation state, summary workflow and context budget."""
from __future__ import annotations

import json
import logging
import threading
from dataclasses import dataclass
from datetime import datetime

from modules import dates, prompts
from modules.formatting import plain_telegram_text
from modules.gemma import GemmaEngine
from modules.storage import StateStore
from modules.summary import (
    PendingTurn,
    SummaryError,
    SummaryPreview,
    SummaryResult,
    SummaryState,
    committed_text,
    format_state_text,
    format_window,
    generate_summary,
    preview_key,
    preview_text,
    unchanged_text,
)

log = logging.getLogger("g4c_ctx.context")


class ContextLimitError(RuntimeError):
    pass


SUMMARY_FAILED_TEXT = (
    "Zusammenfassung gerade nicht möglich. Der bisherige Stand und alle "
    "Beiträge bleiben erhalten."
)
SUMMARY_PREVIEW_FAILED_TEXT = (
    "Vorschlag gerade nicht möglich. Der Stand bleibt unverändert."
)


def _chat_payload(raw: str) -> tuple[str, str | None, bool]:
    try:
        value = json.loads((raw or "").strip())
    except (json.JSONDecodeError, TypeError):
        return (raw or "").strip(), None, False
    if not isinstance(value, dict):
        return (raw or "").strip(), None, False
    answer = value.get("antwort")
    period = value.get("zeitraum")
    write = value.get("schreibwunsch")
    if not isinstance(answer, str):
        return (raw or "").strip(), None, False
    if not isinstance(period, str) or period == "keine":
        period = None
    return answer.strip(), period, write is True


@dataclass(frozen=True)
class SessionKey:
    chat_id: int
    user_id: int | None
    thread_id: int | None = None

    @property
    def kind(self) -> str:
        return "user" if self.user_id is not None else "group"

    @property
    def scope_id(self) -> int:
        return self.user_id if self.kind == "user" else self.chat_id


@dataclass(frozen=True)
class TurnResult:
    text: str
    trimmed: bool
    output_tokens: int
    truncated: bool


class _NullStore:
    def load(self, kind: str, scope_id: int) -> SummaryState:
        return SummaryState()

    def save(self, kind: str, scope_id: int, state: SummaryState, **kwargs) -> None:
        return None

    def delete(self, kind: str, scope_id: int) -> None:
        return None


class ChatSession:
    def __init__(
        self,
        engine: GemmaEngine,
        timezone,
        context_tokens: int,
        output_tokens: int,
        auto_summary_ratio: float = 0.70,
        *,
        key: SessionKey | None = None,
        store: StateStore | None = None,
        title: str = "Kalender",
    ):
        self.engine = engine
        self.timezone = timezone
        self.context_tokens = context_tokens
        self.output_tokens = output_tokens
        self.auto_summary_tokens = int(context_tokens * auto_summary_ratio)
        self._auto_summary_failed_at = 0
        self._last_summary_failed = False
        self.key = key or SessionKey(chat_id=0, user_id=0)
        self.store = store or _NullStore()
        self.title = title
        self._history: list[dict[str, str]] = []
        self._pending: list[PendingTurn] = []
        self._state = self.store.load(self.key.kind, self.key.scope_id)
        self._preview: SummaryPreview | None = None
        self._lock = threading.RLock()
        self._conversation = engine.new_conversation(constrained_json=True)

    def _chat_message(self, text: str, when: datetime, speaker: str) -> str:
        local_when = when.astimezone(self.timezone)
        anchor = prompts.format_user_turn(text, local_when)
        hints = prompts.format_day_month_hints(text, local_when)
        days = prompts.format_resolved_days(local_when)
        return (
            f"Aktueller Nutzer: {speaker}\n"
            f"{days}\n"
            "Gespeicherter Stand (Daten):\n"
            + format_state_text(
                self._state,
                from_date=local_when.date(),
                include_owner=self.key.kind == "group",
            )
            + "\n\n"
            + (hints + "\n" if hints else "")
            + anchor
        )

    def _prompt_tokens(self, text: str) -> int:
        return self.engine.prompt_tokens(self._conversation, text)

    def _rebuild(self) -> None:
        old = self._conversation
        self._conversation = self.engine.new_conversation(
            self._history, constrained_json=True
        )
        self.engine.close_conversation(old)

    def _fit(self, text: str) -> bool:
        trimmed = False
        while self._prompt_tokens(text) + self.output_tokens > self.context_tokens:
            if len(self._history) < 2:
                raise ContextLimitError(
                    "Die Nachricht passt nicht in den verfügbaren Kontext."
                )
            del self._history[:2]
            self._rebuild()
            trimmed = True
        return trimmed

    def _maybe_auto_summary(self, now: datetime) -> None:
        if not self._pending:
            return
        tokens = self._conversation.token_count
        if tokens < self.auto_summary_tokens:
            return
        if self._auto_summary_failed_at and tokens < self._auto_summary_failed_at + 256:
            return
        try:
            result = self.summary_commit(now)
            if result.committed:
                self._auto_summary_failed_at = 0
            else:
                self._auto_summary_failed_at = tokens
        except Exception as exc:
            self._auto_summary_failed_at = tokens
            log.error("Auto-Summary fehlgeschlagen: %s", exc)

    def send(self, text: str, when: datetime, speaker: str = "du") -> TurnResult:
        if when.tzinfo is None:
            raise ValueError("Nachrichtenzeit benötigt eine Zeitzone.")
        local_when = when.astimezone(self.timezone)
        with self._lock:
            self._maybe_auto_summary(local_when)
            message = self._chat_message(text, local_when, speaker)
            trimmed = self._fit(message)
            try:
                result = self.engine.send(
                    self._conversation,
                    message,
                    response_schema=prompts.CHAT_SCHEMA,
                )
            except Exception:
                self._rebuild()
                raise
            answer, period, write = _chat_payload(result.text)
            is_list = bool(period and period in dates.PERIODS and not write)
            if write and period is not None:
                answer = "Vorgemerkt."
            if is_list:
                answer = format_window(
                    self._state,
                    dates.window_for(period, local_when),
                    include_owner=self.key.kind == "group",
                )
                if self._pending:
                    count = len(self._pending)
                    if count == 1:
                        answer += (
                            "\n\nHinweis: 1 neuer Beitrag ist noch nicht "
                            "zusammengefasst."
                        )
                    else:
                        answer += (
                            f"\n\nHinweis: {count} neue Beiträge sind noch "
                            "nicht zusammengefasst."
                        )
            output_text = plain_telegram_text(answer)
            self._history.extend(
                [
                    {"role": "user", "content": message},
                    {"role": "assistant", "content": output_text},
                ]
            )
            if not is_list:
                self._pending.append(
                    PendingTurn(
                        number=len(self._pending) + 1,
                        when=local_when,
                        text=text.strip(),
                        speaker=speaker,
                        calendar_request=write,
                    )
                )
            self._preview = None
            return TurnResult(
                text=output_text,
                trimmed=trimmed,
                output_tokens=result.output_tokens,
                truncated=result.truncated,
            )

    def _summary_failure(
        self, exc: SummaryError, *, preview: bool
    ) -> SummaryResult:
        self._last_summary_failed = True
        if preview:
            log.error(
                "Zusammenfassungsvorschau fehlgeschlagen: %s",
                exc,
            )
        else:
            self._auto_summary_failed_at = self._conversation.token_count
            log.error("Zusammenfassung fehlgeschlagen: %s", exc)
        return SummaryResult(
            text=SUMMARY_PREVIEW_FAILED_TEXT if preview else SUMMARY_FAILED_TEXT,
            state=self._state,
            generated=False,
            committed=False,
        )

    def summary_preview(self, now: datetime) -> SummaryResult:
        with self._lock:
            key = preview_key(self._state, self._pending)
            if not self._pending:
                return SummaryResult(
                    text=unchanged_text(self._state, from_date=now.date()),
                    state=self._state,
                    generated=False,
                    committed=False,
                )
            if self._preview is not None and self._preview.key == key:
                state = self._preview.state
                return SummaryResult(
                    text=preview_text(state, from_date=now.date()),
                    state=state,
                    generated=False,
                    committed=False,
                )
            try:
                proposed = generate_summary(
                    self.engine,
                    self._state,
                    list(self._pending),
                    now,
                    self.context_tokens,
                )
            except SummaryError as exc:
                return self._summary_failure(exc, preview=True)
            self._last_summary_failed = False
            self._preview = SummaryPreview(key=key, state=proposed)
            return SummaryResult(
                text=preview_text(proposed, from_date=now.date()),
                state=proposed,
                generated=True,
                committed=False,
            )

    def summary_commit(self, now: datetime) -> SummaryResult:
        with self._lock:
            if not self._pending:
                return SummaryResult(
                    text=unchanged_text(self._state, from_date=now.date()),
                    state=self._state,
                    generated=False,
                    committed=False,
                )
            key = preview_key(self._state, self._pending)
            generated = False
            try:
                if self._preview is not None and self._preview.key == key:
                    proposed = self._preview.state
                else:
                    proposed = generate_summary(
                        self.engine,
                        self._state,
                        list(self._pending),
                        now,
                        self.context_tokens,
                    )
                    generated = True
            except SummaryError as exc:
                return self._summary_failure(exc, preview=False)
            new_conversation = self.engine.new_conversation(
                constrained_json=True
            )
            try:
                self.store.save(
                    self.key.kind,
                    self.key.scope_id,
                    proposed,
                    title=self.title,
                    when=now,
                )
            except Exception:
                self.engine.close_conversation(new_conversation)
                raise
            old_conversation = self._conversation
            self._conversation = new_conversation
            self._history.clear()
            self._pending.clear()
            self._preview = None
            self._state = proposed
            self._auto_summary_failed_at = 0
            self._last_summary_failed = False
            self.engine.close_conversation(old_conversation)
            return SummaryResult(
                text=committed_text(self._state, from_date=now.date()),
                state=self._state,
                generated=generated,
                committed=True,
            )

    def _replace_conversation(self, state: SummaryState) -> None:
        old_conversation = self._conversation
        self._conversation = self.engine.new_conversation(
            constrained_json=True
        )
        self._history.clear()
        self._pending.clear()
        self._preview = None
        self._state = state
        self._auto_summary_failed_at = 0
        self._last_summary_failed = False
        self.engine.close_conversation(old_conversation)

    def reset(self) -> None:
        with self._lock:
            self._replace_conversation(
                self.store.load(self.key.kind, self.key.scope_id)
            )

    def deleteall(self) -> None:
        with self._lock:
            self.store.delete(self.key.kind, self.key.scope_id)
            self._replace_conversation(SummaryState())

    def close(self) -> None:
        with self._lock:
            self.engine.close_conversation(self._conversation)

    @property
    def token_count(self) -> int:
        with self._lock:
            return self._conversation.token_count

    @property
    def message_count(self) -> int:
        with self._lock:
            return len(self._history)

    @property
    def pending_count(self) -> int:
        with self._lock:
            return len(self._pending)

    @property
    def summary_status(self) -> str | None:
        with self._lock:
            if not self._pending:
                return None
            if self._last_summary_failed:
                return "fehlgeschlagen"
            if self._conversation.token_count >= self.auto_summary_tokens:
                return "fällig"
            return "ausstehend"

    @property
    def state(self) -> SummaryState:
        with self._lock:
            return self._state

    @property
    def roles(self) -> list[str]:
        with self._lock:
            return [item["role"] for item in self._history]


class ChatManager:
    def __init__(
        self,
        engine: GemmaEngine,
        timezone,
        context_tokens: int,
        output_tokens: int,
        auto_summary_ratio: float = 0.70,
        store: StateStore | None = None,
    ):
        self.engine = engine
        self.timezone = timezone
        self.context_tokens = context_tokens
        self.output_tokens = output_tokens
        self.auto_summary_ratio = auto_summary_ratio
        self.store = store or _NullStore()
        self._sessions: dict[SessionKey, ChatSession] = {}
        self._lock = threading.Lock()

    def get(self, key: SessionKey, label: str = "") -> ChatSession:
        with self._lock:
            session = self._sessions.get(key)
            if session is None:
                title = (
                    "Gruppenkalender"
                    if key.kind == "group"
                    else f"Kalender von {label or 'Unbekannt'}"
                )
                session = ChatSession(
                    self.engine,
                    self.timezone,
                    self.context_tokens,
                    self.output_tokens,
                    self.auto_summary_ratio,
                    key=key,
                    store=self.store,
                    title=title,
                )
                self._sessions[key] = session
            return session

    def reset(self, key: SessionKey) -> None:
        with self._lock:
            session = self._sessions.get(key)
        if session is not None:
            session.reset()

    def deleteall(self, key: SessionKey) -> None:
        with self._lock:
            session = self._sessions.get(key)
        if session is not None:
            session.deleteall()
        else:
            self.store.delete(key.kind, key.scope_id)

    def pending_sessions(self) -> list[ChatSession]:
        with self._lock:
            return [s for s in self._sessions.values() if s.pending_count]

    def consolidate_pending(self, now: datetime) -> int:
        count = 0
        for session in self.pending_sessions():
            try:
                result = session.summary_commit(now)
                if result.committed:
                    count += 1
            except Exception as exc:
                logging.getLogger("g4c_ctx.scheduler").error(
                    "Tageskonsolidierung fehlgeschlagen: %s", exc
                )
        return count

    def close(self) -> None:
        with self._lock:
            sessions = list(self._sessions.values())
            self._sessions.clear()
        for session in sessions:
            session.close()
