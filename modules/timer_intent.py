"""Optional one-call time suggestion for timer drafts."""
from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone as dt_timezone

from modules.gemma import GemmaEngine
from modules.timer_time import (
    TimerTimeError,
    absolute_due,
    relative_due,
    resolve_local,
)

log = logging.getLogger("g4c_ctx.timer_intent")

SYSTEM_PROMPT = """Extrahiere aus der Nachricht genau eine Zeitangabe für einen Timer.
Antworte ausschließlich im vorgegebenen JSON.

typ und wert sind Pflicht.
- dauer: wert ist die Anzahl Minuten als Ganzzahl.
- tag: wert ist "<Tage ab heute> <HH:MM>".
- wochentag: wert ist "<Wochentag 1-7> <HH:MM>", Montag=1.
- datum: wert ist "<TT.MM.> <HH:MM>" oder "<TT.MM.JJJJ> <HH:MM>".
- offen: wert ist ein leerer String.

Berechne keine Kalenderdaten. Erfinde keine Zeit.
Wenn keine eindeutige Zeit genannt ist, nutze offen."""

INTENT_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "typ": {
            "type": "string",
            "enum": ["dauer", "tag", "wochentag", "datum", "offen"],
        },
        "wert": {"type": "string", "maxLength": 40},
    },
    "required": ["typ", "wert"],
}
TYPES = {"dauer", "tag", "wochentag", "datum", "offen"}


@dataclass(frozen=True)
class TimeSuggestion:
    due_at: datetime | None
    typ: str | None
    wert: str | None
    raw: str
    status: str
    latency_ms: int
    prompt_tokens: int
    output_tokens: int
    detail: str = ""


class TimerIntent:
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
        self.last: TimeSuggestion | None = None

    def suggest(self, text: str, now: datetime) -> TimeSuggestion:
        conversation = self.engine.new_conversation(
            system_prompt=SYSTEM_PROMPT,
            max_output_tokens=self.output_tokens,
            constrained_json=True,
        )
        prompt_tokens = 0
        started = time.perf_counter()
        try:
            prompt_tokens = int(conversation.token_count) + int(
                self.engine.prompt_tokens(conversation, text)
            )
            if prompt_tokens + self.output_tokens > self.context_tokens:
                raise ValueError("Kontextlimit")
            generation = self.engine.send(
                conversation,
                text,
                response_schema=INTENT_SCHEMA,
            )
            latency_ms = int((time.perf_counter() - started) * 1000)
            raw = generation.text
            if generation.truncated:
                result = TimeSuggestion(
                    None, None, None, raw, "invalid", latency_ms,
                    prompt_tokens, int(generation.output_tokens), "unvollständig",
                )
            else:
                result = self._parse(
                    raw, now, latency_ms, prompt_tokens,
                    int(generation.output_tokens),
                )
        except Exception as exc:
            latency_ms = int((time.perf_counter() - started) * 1000)
            log.error("Zeitvorschlag fehlgeschlagen: %s", type(exc).__name__)
            result = TimeSuggestion(
                None, None, None, "", "error", latency_ms,
                prompt_tokens, 0, type(exc).__name__,
            )
        finally:
            self.engine.close_conversation(conversation)
        self.last = result
        return result

    def _parse(
        self,
        raw: str,
        now: datetime,
        latency_ms: int,
        prompt_tokens: int,
        output_tokens: int,
    ) -> TimeSuggestion:
        try:
            payload = json.loads(raw)
            if not isinstance(payload, dict):
                raise ValueError("kein Objekt")
            typ = payload.get("typ")
            wert = payload.get("wert")
            if typ not in TYPES or not isinstance(wert, str):
                raise ValueError("ungültiger Vertrag")
            if typ == "offen":
                return TimeSuggestion(
                    None, typ, wert, raw, "open", latency_ms,
                    prompt_tokens, output_tokens,
                )
            due = self._resolve(typ, wert.strip(), now)
            return TimeSuggestion(
                due, typ, wert, raw, "ok", latency_ms,
                prompt_tokens, output_tokens,
            )
        except (ValueError, TimerTimeError, json.JSONDecodeError) as exc:
            return TimeSuggestion(
                None, None, None, raw, "invalid", latency_ms,
                prompt_tokens, output_tokens, str(exc),
            )

    def _resolve(self, typ: str, wert: str, now: datetime) -> datetime:
        if typ == "dauer":
            try:
                minutes = int(wert)
            except ValueError as exc:
                raise TimerTimeError("Dauer ist keine Ganzzahl") from exc
            return relative_due(minutes, now)
        parts = wert.split()
        if len(parts) != 2:
            raise TimerTimeError("Zeitformat ungültig")
        first, clock_text = parts
        try:
            hour, minute = clock_text.split(":")
            clock = datetime.strptime(f"{hour}:{minute}", "%H:%M").time()
        except ValueError as exc:
            raise TimerTimeError("Uhrzeit ungültig") from exc
        if typ == "tag":
            try:
                days = int(first)
            except ValueError as exc:
                raise TimerTimeError("Tage sind keine Ganzzahl") from exc
            if days < 0 or days > 3660:
                raise TimerTimeError("Tage außerhalb des Bereichs")
            return absolute_due(
                now.astimezone(self.timezone).date() + timedelta(days=days),
                clock,
                self.timezone,
                now,
            )
        if typ == "wochentag":
            try:
                target = int(first)
            except ValueError as exc:
                raise TimerTimeError("Wochentag ist keine Ganzzahl") from exc
            if not 1 <= target <= 7:
                raise TimerTimeError("Wochentag außerhalb des Bereichs")
            days = (target - 1 - now.astimezone(self.timezone).weekday()) % 7
            day = now.astimezone(self.timezone).date() + timedelta(days=days)
            due = resolve_local(day, clock, self.timezone)
            if due <= now.astimezone(dt_timezone.utc):
                due = resolve_local(day + timedelta(days=7), clock, self.timezone)
            return due
        if typ == "datum":
            day = self._date(first, clock, now)
            return absolute_due(day, clock, self.timezone, now)
        raise TimerTimeError("unbekannter Typ")

    def _date(self, value: str, clock, now: datetime) -> date:
        pieces = value.strip().rstrip(".").split(".")
        try:
            if len(pieces) == 2:
                day, month = int(pieces[0]), int(pieces[1])
                year = now.astimezone(self.timezone).year
                candidate = date(year, month, day)
                due = resolve_local(candidate, clock, self.timezone)
                if due <= now.astimezone(dt_timezone.utc):
                    candidate = date(year + 1, month, day)
                return candidate
            if len(pieces) == 3:
                return date(int(pieces[2]), int(pieces[1]), int(pieces[0]))
        except ValueError as exc:
            raise TimerTimeError("Datum ungültig") from exc
        raise TimerTimeError("Datum ungültig")
