"""In-memory, non-persistent speaker labels for group conversations."""
from __future__ import annotations

import re
import threading

MAX_LABEL = 24
_CONTROL = re.compile(r"[\x00-\x1f\x7f]+")
_SPACE = re.compile(r"\s+")
_TRIM = " \t:;,-"


def clean_name(value: str) -> str:
    text = _CONTROL.sub(" ", str(value or ""))
    text = _SPACE.sub(" ", text).strip(_TRIM)
    if not text:
        return "Teilnehmer"
    return text[:MAX_LABEL].rstrip(_TRIM) or "Teilnehmer"


class SpeakerRegistry:
    def __init__(self):
        self._by_user: dict[tuple[int, int], str] = {}
        self._by_chat: dict[int, set[str]] = {}
        self._lock = threading.RLock()

    def label(self, chat_id: int, user_id: int, display_name: str) -> str:
        key = (int(chat_id), int(user_id))
        with self._lock:
            existing = self._by_user.get(key)
            if existing is not None:
                return existing
            used = self._by_chat.setdefault(int(chat_id), set())
            base = clean_name(display_name)
            candidate = base
            suffix = 2
            while candidate.casefold() in used:
                suffix_text = f" {suffix}"
                candidate = base[: MAX_LABEL - len(suffix_text)].rstrip() + suffix_text
                suffix += 1
            used.add(candidate.casefold())
            self._by_user[key] = candidate
            return candidate

    def existing(self, chat_id: int, user_id: int) -> str | None:
        with self._lock:
            return self._by_user.get((int(chat_id), int(user_id)))

    def labels(self, chat_id: int) -> dict[int, str]:
        with self._lock:
            return {
                user_id: label
                for (chat, user_id), label in self._by_user.items()
                if chat == int(chat_id)
            }
