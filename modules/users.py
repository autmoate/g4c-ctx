"""Deterministic Telegram ID to display-label mapping."""
from __future__ import annotations


class UserDirectory:
    def __init__(self, configured: dict[int, str] | None = None):
        self._configured = dict(configured or {})
        self._learned: dict[int, str] = {}

    def learn(self, user) -> None:
        user_id = getattr(user, "id", None)
        if not isinstance(user_id, int) or user_id in self._configured:
            return
        full_name = (getattr(user, "full_name", "") or "").strip()
        username = (getattr(user, "username", "") or "").strip()
        label = full_name or username or "Unbekannt"
        self._learned[user_id] = label

    def label(self, user) -> str:
        self.learn(user)
        user_id = getattr(user, "id", None)
        labels = self._labels()
        return labels.get(user_id, "Unbekannt")

    def _labels(self) -> dict[int, str]:
        base = dict(self._learned)
        base.update(self._configured)
        grouped: dict[str, list[int]] = {}
        for user_id, label in base.items():
            clean = label.strip() or "Unbekannt"
            grouped.setdefault(clean.casefold(), []).append(user_id)
        result: dict[int, str] = {}
        for user_ids in grouped.values():
            for index, user_id in enumerate(sorted(user_ids), start=1):
                clean = (base[user_id].strip() or "Unbekannt")
                result[user_id] = clean if index == 1 else f"{clean} ({index})"
        return result
