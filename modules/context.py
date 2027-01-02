"""In-memory conversation sessions with context-budget trimming."""
from __future__ import annotations

import threading
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any

from modules.gemma import GemmaEngine

MAX_SESSIONS = 32
RESERVED_TOKENS = 64


class ContextLimitError(RuntimeError):
    pass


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


@dataclass
class _Session:
    conversation: Any
    history: list[dict[str, str]] = field(default_factory=list)
    lock: threading.RLock = field(default_factory=threading.RLock)


class ChatManager:
    def __init__(
        self,
        engine: GemmaEngine,
        *,
        system_prompt: str,
        context_tokens: int,
        output_tokens: int,
        max_sessions: int = MAX_SESSIONS,
    ):
        self.engine = engine
        self.system_prompt = system_prompt
        self.context_tokens = int(context_tokens)
        self.output_tokens = int(output_tokens)
        self.max_sessions = int(max_sessions)
        self._sessions: OrderedDict[SessionKey, _Session] = OrderedDict()
        self._lock = threading.RLock()

    def _new_conversation(self, messages: list[dict[str, str]] | None = None):
        return self.engine.new_conversation(
            messages=messages or [],
            system_prompt=self.system_prompt,
            max_output_tokens=self.output_tokens,
        )

    def _new_session(self) -> _Session:
        return _Session(conversation=self._new_conversation())

    def _get(self, key: SessionKey) -> _Session:
        with self._lock:
            session = self._sessions.get(key)
            if session is None:
                session = self._new_session()
                self._sessions[key] = session
            self._sessions.move_to_end(key)
            while len(self._sessions) > self.max_sessions:
                _, evicted = self._sessions.popitem(last=False)
                self._close_quietly(evicted.conversation)
            return session

    def _close_quietly(self, conversation: Any) -> None:
        try:
            self.engine.close_conversation(conversation)
        except Exception:
            pass

    def _needed(self, conversation: Any, text: str) -> int:
        prompt_tokens = int(self.engine.prompt_tokens(conversation, text))
        return int(conversation.token_count) + prompt_tokens + self.output_tokens + RESERVED_TOKENS

    def _rebuild(self, session: _Session, text: str) -> bool:
        history = list(session.history)
        while True:
            candidate = self._new_conversation(history)
            if self._needed(candidate, text) <= self.context_tokens:
                old = session.conversation
                session.conversation = candidate
                session.history = history
                self._close_quietly(old)
                return True
            self._close_quietly(candidate)
            if not history:
                return False
            history = history[2:] if len(history) >= 2 else []

    def send(
        self,
        key: SessionKey,
        text: str,
        *,
        speaker: str | None = None,
    ) -> TurnResult:
        model_text = f"{speaker}: {text}" if speaker and key.kind == "group" else text
        session = self._get(key)
        with session.lock:
            trimmed = False
            if self._needed(session.conversation, model_text) > self.context_tokens:
                trimmed = True
                if not self._rebuild(session, model_text):
                    raise ContextLimitError("Nachricht überschreitet das Kontextlimit.")
            generation = self.engine.send(session.conversation, model_text)
            session.history.append({"role": "user", "content": model_text})
            session.history.append({"role": "assistant", "content": generation.text})
            return TurnResult(
                text=generation.text,
                trimmed=trimmed,
                output_tokens=int(generation.output_tokens),
                truncated=bool(generation.truncated),
            )

    def reset(self, key: SessionKey) -> None:
        with self._lock:
            session = self._sessions.pop(key, None)
        if session is not None:
            with session.lock:
                self._close_quietly(session.conversation)

    def status(self, key: SessionKey) -> tuple[int, int]:
        session = self._get(key)
        with session.lock:
            return int(session.conversation.token_count), len(session.history)

    def close(self) -> None:
        with self._lock:
            sessions = list(self._sessions.values())
            self._sessions.clear()
        for session in sessions:
            with session.lock:
                self._close_quietly(session.conversation)
