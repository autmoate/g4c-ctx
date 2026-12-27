"""Shared Telegram session keys and model results."""
from __future__ import annotations

from dataclasses import dataclass


class ContextLimitError(RuntimeError):
    pass


@dataclass(frozen=True)
class SessionKey:
    chat_id: int
    user_id: int | None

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
