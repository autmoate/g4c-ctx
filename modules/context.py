"""Per-chat conversation state, summary workflow and context budget."""
from __future__ import annotations

import threading
from dataclasses import dataclass
from datetime import datetime

from modules import prompts
from modules.gemma import GemmaEngine
from modules.summary import (
    PendingTurn,
    SummaryPreview,
    SummaryResult,
    SummaryState,
    committed_text,
    format_state_data,
    generate_summary,
    preview_key,
    preview_text,
    unchanged_text,
)


class ContextLimitError(RuntimeError):
    pass


@dataclass(frozen=True)
class SessionKey:
    chat_id: int
    user_id: int
    thread_id: int | None = None


@dataclass(frozen=True)
class TurnResult:
    text: str
    trimmed: bool
    output_tokens: int
    truncated: bool


class ChatSession:
    def __init__(
        self,
        engine: GemmaEngine,
        timezone,
        context_tokens: int,
        output_tokens: int,
    ):
        self.engine = engine
        self.timezone = timezone
        self.context_tokens = context_tokens
        self.output_tokens = output_tokens
        self._history: list[dict[str, str]] = []
        self._pending: list[PendingTurn] = []
        self._state = SummaryState()
        self._preview: SummaryPreview | None = None
        self._lock = threading.Lock()
        self._conversation = engine.new_conversation()

    def _chat_message(self, text: str, when: datetime) -> str:
        anchor = prompts.format_user_turn(text, when.astimezone(self.timezone))
        return (
            "Gespeicherter Stand (Daten):\n"
            + format_state_data(self._state)
            + "\n\n"
            + anchor
        )

    def _prompt_tokens(self, text: str) -> int:
        return self.engine.prompt_tokens(self._conversation, text)

    def _rebuild(self) -> None:
        old = self._conversation
        self._conversation = self.engine.new_conversation(self._history)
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

    def send(self, text: str, when: datetime) -> TurnResult:
        if when.tzinfo is None:
            raise ValueError("Nachrichtenzeit benötigt eine Zeitzone.")
        local_when = when.astimezone(self.timezone)
        message = self._chat_message(text, local_when)
        with self._lock:
            trimmed = self._fit(message)
            try:
                result = self.engine.send(self._conversation, message)
            except Exception:
                self._rebuild()
                raise
            self._history.extend(
                [
                    {"role": "user", "content": message},
                    {"role": "assistant", "content": result.text},
                ]
            )
            self._pending.append(
                PendingTurn(
                    number=len(self._pending) + 1,
                    when=local_when,
                    text=text.strip(),
                    answer=result.text,
                )
            )
            self._preview = None
            return TurnResult(
                text=result.text,
                trimmed=trimmed,
                output_tokens=result.output_tokens,
                truncated=result.truncated,
            )

    def summary_preview(self, now: datetime) -> SummaryResult:
        with self._lock:
            key = preview_key(self._state, self._pending)
            if not self._pending:
                return SummaryResult(
                    text=unchanged_text(self._state),
                    state=self._state,
                    generated=False,
                    committed=False,
                )
            if self._preview is not None and self._preview.key == key:
                state = self._preview.state
                return SummaryResult(
                    text=preview_text(state),
                    state=state,
                    generated=False,
                    committed=False,
                )
            proposed = generate_summary(
                self.engine,
                self._state,
                list(self._pending),
                now,
                self.context_tokens,
            )
            self._preview = SummaryPreview(key=key, state=proposed)
            return SummaryResult(
                text=preview_text(proposed),
                state=proposed,
                generated=True,
                committed=False,
            )

    def summary_commit(self, now: datetime) -> SummaryResult:
        with self._lock:
            if not self._pending:
                return SummaryResult(
                    text=unchanged_text(self._state),
                    state=self._state,
                    generated=False,
                    committed=False,
                )
            key = preview_key(self._state, self._pending)
            generated = False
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
            new_conversation = self.engine.new_conversation()
            old_conversation = self._conversation
            self._conversation = new_conversation
            self._history.clear()
            self._pending.clear()
            self._preview = None
            self._state = proposed
            self.engine.close_conversation(old_conversation)
            return SummaryResult(
                text=committed_text(self._state),
                state=self._state,
                generated=generated,
                committed=True,
            )

    def reset(self) -> None:
        with self._lock:
            new_conversation = self.engine.new_conversation()
            old_conversation = self._conversation
            self._conversation = new_conversation
            self._history.clear()
            self._pending.clear()
            self._preview = None
            self._state = SummaryState()
            self.engine.close_conversation(old_conversation)

    def close(self) -> None:
        with self._lock:
            self.engine.close_conversation(self._conversation)

    @property
    def message_count(self) -> int:
        with self._lock:
            return len(self._history)

    @property
    def pending_count(self) -> int:
        with self._lock:
            return len(self._pending)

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
    ):
        self.engine = engine
        self.timezone = timezone
        self.context_tokens = context_tokens
        self.output_tokens = output_tokens
        self._sessions: dict[SessionKey, ChatSession] = {}
        self._lock = threading.Lock()

    def get(self, key: SessionKey) -> ChatSession:
        with self._lock:
            session = self._sessions.get(key)
            if session is None:
                session = ChatSession(
                    self.engine,
                    self.timezone,
                    self.context_tokens,
                    self.output_tokens,
                )
                self._sessions[key] = session
            return session

    def reset(self, key: SessionKey) -> None:
        with self._lock:
            session = self._sessions.get(key)
        if session is not None:
            session.reset()

    def close(self) -> None:
        with self._lock:
            sessions = list(self._sessions.values())
            self._sessions.clear()
        for session in sessions:
            session.close()
