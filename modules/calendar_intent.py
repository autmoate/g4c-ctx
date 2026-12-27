"""Immediate structured calendar interpretation experiment."""
from __future__ import annotations

import json
import logging
import threading
from dataclasses import replace
from datetime import date, datetime, time, timedelta
from types import SimpleNamespace

from telegram import Update
from telegram.ext import Application, ContextTypes, MessageHandler, filters

from modules.calendar_store import (
    CalendarDraft,
    CalendarEvent,
    CalendarStore,
    StoreError,
    scope_for,
)
from modules.config import Config
from modules.context import ContextLimitError, TurnResult
from modules.formatting import plain_telegram_text
from modules.gemma import GemmaEngine
from modules.stt import SttManager
from modules.telegram_bot import _on_update
from modules.users import UserDirectory

log = logging.getLogger("g4c_ctx.calendar_intent")

ACTIONS = {
    "eintragen": {"termine"},
    "aendern": {"aenderungen"},
    "absagen": {"ids"},
    "anzeigen": {"von", "bis", "alle"},
    "antworten": {"antwort"},
}
DATE_PATTERN = r"^([0-9]{4}-[0-9]{2}-[0-9]{2}|[0-9]{1,2}[.][0-9]{1,2}[.][0-9]{4})$"
TIME_PATTERN = r"^([01]\d|2[0-3]):[0-5]\d$"
WEEKDAYS = (
    "Montag",
    "Dienstag",
    "Mittwoch",
    "Donnerstag",
    "Freitag",
    "Samstag",
    "Sonntag",
)
HISTORY_LIMIT = 6

SYSTEM_PROMPT = """Du bist ein Kalenderparser für einen Familienkalender.
Antworte ausschließlich im vorgegebenen JSON-Schema und wähle genau eine Aktion.

eintragen: neue Termine in "termine"; Pflicht sind titel und datum, optional
uhrzeit und bis. Mehrere Termine sind erlaubt. Keine Dauer erfinden.
aendern: bestehende Termine in "aenderungen" mit id und mindestens einem
geänderten Feld. ids stehen im aktuellen Kalender als T1, T2, ...
absagen: bestehende ids in "ids".
anzeigen: Bei allen Terminen ohne zeitliche Einschränkung setze nur "alle":true.
Für einen Zeitraum nutze "von" und "bis". Für einen Tag sind beide gleich.
antworten: normale Antwort oder Rückfrage in "antwort", wenn keine
Kalenderänderung nötig ist. Bei "antworten" darfst du niemals behaupten, eine
Änderung ausgeführt oder gespeichert zu haben. Bestätigungen erfolgen nur
durch Python nach erfolgreicher Aktion.

Der aktuelle Kalender ist die einzige verbindliche Datenquelle. Nutze nur
IDs, die dort stehen. Erfinde keine Termine, Zeiten oder Enddaten. Deutsche
Datumsangaben: Tag vor Monat. Relative Angaben beziehen sich auf den
Zeitpunkt der Nachricht. Eine reine Auskunftsfrage ändert nichts.
Eine als Frage formulierte eindeutige Bitte darf eine Änderung sein. Bei Unklarheit
antworte mit einer kurzen Rückfrage. Erwähne keine technischen IDs in
"antwort".

Übernimm vollständige numerische Daten im Eingabeformat (T.M.JJJJ oder
JJJJ-MM-TT). Für relative Tage nutze den Kalenderbezug. Für Termine ohne
Jahr beachte den Jahreswechsel. Eine Spanne ist EIN Termin mit datum und bis.
Übernimm eine angegebene Uhrzeit. Gib nur die Felder der gewählten Aktion aus."""

INTENT_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "aktion": {"type": "string", "enum": list(ACTIONS)},
        "antwort": {"type": "string", "maxLength": 800},
        "termine": {
            "type": "array",
            "maxItems": 8,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "titel": {"type": "string", "maxLength": 120},
                    "datum": {"type": "string", "pattern": DATE_PATTERN},
                    "uhrzeit": {"type": "string", "pattern": TIME_PATTERN},
                    "bis": {"type": "string", "pattern": DATE_PATTERN},
                },
                "required": ["titel", "datum"],
            },
        },
        "aenderungen": {
            "type": "array",
            "maxItems": 8,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "id": {"type": "integer", "minimum": 1},
                    "titel": {"type": "string", "maxLength": 120},
                    "datum": {"type": "string", "pattern": DATE_PATTERN},
                    "uhrzeit": {"type": "string", "pattern": TIME_PATTERN},
                    "bis": {"type": "string", "pattern": DATE_PATTERN},
                },
                "required": ["id"],
            },
        },
        "ids": {
            "type": "array",
            "maxItems": 8,
            "items": {"type": "integer", "minimum": 1},
        },
        "alle": {"type": "boolean"},
        "von": {"type": "string", "pattern": DATE_PATTERN},
        "bis": {"type": "string", "pattern": DATE_PATTERN},
    },
    "required": ["aktion"],
}


class IntentError(RuntimeError):
    pass


def _german_date(value: date) -> str:
    return value.strftime("%d.%m.%Y")


def _event_range(event: CalendarEvent) -> str:
    if event.end is not None and event.end != event.start:
        return f"{_german_date(event.start)}–{_german_date(event.end)}"
    return _german_date(event.start)


def _event_line(event: CalendarEvent) -> str:
    parts = [f"T{event.id}", _event_range(event)]
    if event.time is not None:
        parts.append(event.time.strftime("%H:%M"))
    parts.extend([event.title, event.owner])
    return " | ".join(parts)


def _display_line(event: CalendarEvent) -> str:
    clock = f"{event.time:%H:%M} Uhr" if event.time else "Ganztägig"
    return f"• {_event_range(event)}, {clock}: {event.title} ({event.owner})"


def _parse_date(value, label: str, today: date) -> date:
    if not isinstance(value, str):
        raise IntentError(f"{label} fehlt.")
    try:
        # Structured value only. User messages and transcripts are never parsed here.
        if "." in value:
            parsed = datetime.strptime(value, "%d.%m.%Y").date()
        else:
            parsed = date.fromisoformat(value)
    except ValueError as exc:
        raise IntentError(f"{label} ist ungültig.") from exc
    if not (
        today - timedelta(days=366 * 5)
        <= parsed
        <= today + timedelta(days=366 * 5)
    ):
        raise IntentError(f"{label} liegt außerhalb des zulässigen Bereichs.")
    return parsed


def _parse_time(value) -> time | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise IntentError("Die Uhrzeit ist ungültig.")
    try:
        return time.fromisoformat(value)
    except ValueError as exc:
        raise IntentError("Die Uhrzeit ist ungültig.") from exc


def _clean_title(value) -> str:
    if not isinstance(value, str) or not value.strip():
        raise IntentError("Der Titel fehlt.")
    title = " ".join(value.split()).strip()
    if len(title) > 120:
        raise IntentError("Der Titel ist zu lang.")
    return title


def _format_anchor(now: datetime) -> str:
    return (
        f"{WEEKDAYS[now.weekday()]}, {now:%d.%m.%Y}, {now:%H:%M} Uhr "
        f"({now.tzname() or 'lokal'})"
    )


def _relative_days(now: datetime) -> str:
    today = now.date()
    return (
        f"Heute: {today.isoformat()}\n"
        f"Morgen: {(today + timedelta(days=1)).isoformat()}\n"
        f"Übermorgen: {(today + timedelta(days=2)).isoformat()}"
    )


class CalendarSession:
    def __init__(
        self,
        engine: GemmaEngine,
        timezone,
        timezone_name: str,
        context_tokens: int,
        output_tokens: int,
        store: CalendarStore,
        key,
    ):
        self.engine = engine
        self.timezone = timezone
        self.timezone_name = timezone_name
        self.context_tokens = context_tokens
        self.output_tokens = output_tokens
        self.store = store
        self.scope = scope_for(key)
        self._events: list[CalendarEvent] | None = None
        self._recent_ids: list[int] = []
        self._history: list[dict[str, str]] = []
        self._last_needed = 0
        self._lock = threading.RLock()

    def _load_events(self) -> list[CalendarEvent]:
        self._events = self.store.all(self.scope)
        return self._events

    def _ensure_state(self, now: datetime) -> None:
        if self._events is None:
            self._load_events()

    def _remember(self, ids: list[int]) -> None:
        for event_id in ids:
            if event_id in self._recent_ids:
                self._recent_ids.remove(event_id)
            self._recent_ids.append(event_id)
        self._recent_ids = self._recent_ids[-12:]

    def _calendar_text(self, events: list[CalendarEvent]) -> str:
        lines = [_event_line(event) for event in events]
        return "\n".join(lines) if lines else "- keine"

    def _context_events(self, today: date) -> list[CalendarEvent]:
        current = self.store.context(self.scope, today)
        seen = {event.id for event in current}
        recent = [
            event
            for event in (self._events or [])
            if event.id in self._recent_ids and event.id not in seen
        ]
        return sorted(
            current + recent,
            key=lambda event: (event.start, event.time or time(0, 0), event.id),
        )

    def _history_text(self, history: list[dict[str, str]]) -> str:
        if not history:
            return "- keine"
        lines: list[str] = []
        for turn in history:
            lines.append(f"{turn['speaker']}: {turn['text']}")
            lines.append(f"Assistent: {turn['answer']}")
        return "\n".join(lines)

    def _prompt(
        self,
        now: datetime,
        speaker: str,
        text: str,
        history: list[dict[str, str]],
        events: list[CalendarEvent],
    ) -> str:
        return (
            f"Zeitpunkt der Nachricht: {_format_anchor(now)}\n"
            f"Zeitzone: {self.timezone_name}\n"
            f"{_relative_days(now)}\n"
            "Bei nur einem genannten Tag sind von und bis genau dieser Tag.\n"
            f"Absender: {speaker}\n\n"
            "Beispiele für die Form:\n"
            f"- Eintragen: \"Trag morgen um zehn Werkstatt ein.\" -> "
            f"{{\"aktion\":\"eintragen\",\"termine\":[{{\"titel\":\"Werkstatt\","
            f"\"datum\":\"{(now.date() + timedelta(days=1)).isoformat()}\",\"uhrzeit\":\"10:00\"}}]}}\n"
            f"- Anzeigen: \"Was steht morgen an?\" -> "
            f"{{\"aktion\":\"anzeigen\",\"von\":\"{(now.date() + timedelta(days=1)).isoformat()}\","
            f"\"bis\":\"{(now.date() + timedelta(days=1)).isoformat()}\"}}\n"
            '- Alle Termine: {"aktion":"anzeigen","alle":true}\n'
            "- Reine Frage: \"Ist morgen etwas geplant?\" -> anzeigen, niemals eintragen.\n"
            f"- Absagen: \"Lösch T{events[0].id if events else 1}.\" -> "
            f"{{\"aktion\":\"absagen\",\"ids\":[{events[0].id if events else 1}]}}\n\n"
            "Aktueller Kalender:\n"
            f"{self._calendar_text(events)}\n\n"
            "Letzte Nachrichten:\n"
            f"{self._history_text(history)}\n\n"
            f"Neue Nachricht: {(text or '').strip()}\n\n"
            "Wähle jetzt genau eine Aktion und antworte nur mit dem JSON."
        )

    def _model_call(
        self, now: datetime, speaker: str, text: str
    ) -> tuple[object, list[dict[str, str]], bool, set[int]]:
        history = list(self._history)
        events = self._context_events(now.date())
        trimmed = False
        while True:
            prompt = self._prompt(now, speaker, text, history, events)
            conversation = self.engine.new_conversation(
                system_prompt=SYSTEM_PROMPT,
                max_output_tokens=self.output_tokens,
                constrained_json=True,
            )
            try:
                needed = (
                    int(conversation.token_count)
                    + self.engine.prompt_tokens(conversation, prompt)
                    + self.output_tokens
                )
                if needed > self.context_tokens:
                    if history:
                        history.pop(0)
                        trimmed = True
                        continue
                    if events:
                        events = events[:-1]
                        continue
                    raise ContextLimitError(
                        "Die Nachricht passt nicht in den verfügbaren Kontext."
                    )
                self._last_needed = needed
                result = self.engine.send(
                    conversation,
                    prompt,
                    response_schema=INTENT_SCHEMA,
                )
                return result, history, trimmed, {
                    event.id for event in events
                }
            finally:
                self.engine.close_conversation(conversation)

    def _display(self, start: date | None = None, end: date | None = None) -> str:
        events = (
            self.store.all(self.scope)
            if start is None or end is None
            else self.store.between(self.scope, start, end)
        )
        if start is None or end is None:
            heading = "Alle Termine"
            empty = "Es sind keine Termine eingetragen."
        else:
            label = _german_date(start)
            if start != end:
                label += f"–{_german_date(end)}"
            heading = f"Termine für {label}"
            empty = f"Für {label} sind keine Termine eingetragen."
        if not events:
            return empty
        return heading + ":\n" + "\n".join(_display_line(event) for event in events)

    def _apply(
        self,
        payload: dict,
        speaker: str,
        today: date,
        allowed_ids: set[int],
    ) -> str:
        action = payload.get("aktion")
        if not isinstance(action, str) or action not in ACTIONS:
            raise IntentError("Die Aktion ist ungültig.")

        if payload.keys() - {"aktion"} - ACTIONS[action]:
            raise IntentError("Die Aktion ist nicht eindeutig.")

        if action == "antworten":
            answer = payload.get("antwort")
            if not isinstance(answer, str) or not answer.strip():
                raise IntentError("Die Antwort fehlt.")
            return plain_telegram_text(answer.strip())

        if action == "anzeigen":
            if payload.get("alle") is True:
                if "von" in payload or "bis" in payload:
                    raise IntentError("Der Zeitraum ist nicht eindeutig.")
                return self._display()
            start = _parse_date(payload.get("von"), "Das Startdatum", today)
            end = _parse_date(payload.get("bis"), "Das Enddatum", today)
            if end < start:
                raise IntentError("Der Zeitraum ist ungültig.")
            return self._display(start, end)

        self._load_events()

        if action == "eintragen":
            raw = payload.get("termine")
            if not isinstance(raw, list) or not raw:
                raise IntentError("Es fehlen Termine.")
            drafts: list[CalendarDraft] = []
            for item in raw:
                if not isinstance(item, dict):
                    raise IntentError("Ein Termin ist ungültig.")
                title = _clean_title(item.get("titel"))
                start = _parse_date(item.get("datum"), "Das Datum", today)
                end = (
                    _parse_date(item.get("bis"), "Das Enddatum", today)
                    if item.get("bis") is not None
                    else None
                )
                if end is not None and end < start:
                    raise IntentError("Das Enddatum liegt vor dem Startdatum.")
                clock = _parse_time(item.get("uhrzeit"))
                drafts.append(CalendarDraft(title, start, end, clock, speaker))
            try:
                saved = self.store.insert_many(self.scope, drafts)
            except StoreError as exc:
                raise IntentError("Speichern fehlgeschlagen; keine Änderung.") from exc
            self._load_events()
            self._remember([event.id for event in saved])
            return "Eingetragen:\n" + "\n".join(
                _display_line(event) for event in saved
            )

        if action == "aendern":
            raw = payload.get("aenderungen")
            if not isinstance(raw, list) or not raw:
                raise IntentError("Es fehlen Änderungen.")
            current = {event.id: event for event in self._events}
            changed: dict[int, CalendarEvent] = {}
            for item in raw:
                if not isinstance(item, dict):
                    raise IntentError("Eine Änderung ist ungültig.")
                event_id = item.get("id")
                if type(event_id) is not int or event_id not in allowed_ids:
                    raise IntentError(
                        "Der Termin war nicht im übergebenen Kalenderauszug."
                    )
                if event_id not in current:
                    raise IntentError("Der Termin wurde nicht gefunden.")
                if event_id in changed:
                    raise IntentError("Ein Termin wurde mehrfach geändert.")
                old = current[event_id]
                title = (
                    _clean_title(item["titel"])
                    if "titel" in item
                    else old.title
                )
                start = (
                    _parse_date(item["datum"], "Das Datum", today)
                    if "datum" in item
                    else old.start
                )
                end = (
                    _parse_date(item["bis"], "Das Enddatum", today)
                    if "bis" in item
                    else old.end
                )
                if end is not None and end < start:
                    raise IntentError("Das Enddatum liegt vor dem Startdatum.")
                clock = (
                    _parse_time(item["uhrzeit"])
                    if "uhrzeit" in item
                    else old.time
                )
                candidate = replace(
                    old, title=title, start=start, end=end, time=clock
                )
                if candidate == old:
                    raise IntentError("Die Angaben entsprechen dem bisherigen Stand.")
                changed[event_id] = candidate
            try:
                saved = self.store.replace_many(
                    self.scope, list(changed.values())
                )
            except StoreError as exc:
                raise IntentError("Speichern fehlgeschlagen; keine Änderung.") from exc
            self._load_events()
            self._remember([event.id for event in saved])
            return "Geändert:\n" + "\n".join(
                _display_line(event) for event in saved
            )

        if action == "absagen":
            ids = payload.get("ids")
            if not isinstance(ids, list) or not ids:
                raise IntentError("Es fehlen Termine.")
            current = {event.id: event for event in self._events}
            selected: list[CalendarEvent] = []
            seen: set[int] = set()
            for event_id in ids:
                if type(event_id) is not int or event_id in seen:
                    raise IntentError("Die Terminauswahl ist ungültig.")
                if event_id not in allowed_ids:
                    raise IntentError(
                        "Ein Termin war nicht im übergebenen Kalenderauszug."
                    )
                seen.add(event_id)
                event = current.get(event_id)
                if event is None:
                    raise IntentError("Der Termin wurde nicht gefunden.")
                selected.append(event)
            try:
                removed = self.store.delete_many(self.scope, list(seen))
            except StoreError as exc:
                raise IntentError("Speichern fehlgeschlagen; keine Änderung.") from exc
            self._load_events()
            self._remember(list(seen))
            return "Abgesagt:\n" + "\n".join(
                _display_line(event) for event in removed
            )

        raise IntentError("Die Aktion ist ungültig.")

    def send(self, text: str, when: datetime, speaker: str = "du") -> TurnResult:
        if when.tzinfo is None:
            raise ValueError("Nachrichtenzeit benötigt eine Zeitzone.")
        with self._lock:
            self._ensure_state(when)
            generation, history, trimmed, allowed_ids = self._model_call(
                when, speaker, text
            )
            try:
                if generation.truncated:
                    raise IntentError("Die Ausgabe war unvollständig.")
                payload = json.loads(generation.text)
                if not isinstance(payload, dict):
                    raise IntentError("Die Antwort ist kein JSON-Objekt.")
                answer = self._apply(
                    payload,
                    speaker,
                    when.astimezone(self.timezone).date(),
                    allowed_ids,
                )
            except json.JSONDecodeError:
                answer = "Das habe ich nicht verstanden."
            except IntentError as exc:
                answer = f"Keine Änderung. {exc}"
            self._history = history
            self._history.append(
                {"speaker": speaker, "text": text.strip(), "answer": answer}
            )
            self._history = self._history[-HISTORY_LIMIT:]
            return TurnResult(
                text=answer,
                trimmed=trimmed,
                output_tokens=generation.output_tokens,
                truncated=generation.truncated,
            )

    def reset(self) -> None:
        with self._lock:
            self._load_events()
            self._recent_ids.clear()
            self._history.clear()
            self._last_needed = 0

    def close(self) -> None:
        return None

    @property
    def token_count(self) -> int:
        with self._lock:
            return self._last_needed

    @property
    def message_count(self) -> int:
        with self._lock:
            return len(self._history) * 2

    @property
    def state(self) -> SimpleNamespace:
        with self._lock:
            if self._events is None:
                self._load_events()
            return SimpleNamespace(appointments=tuple(self._events))


class CalendarIntentManager:
    help_text = (
        "Kalender-Intent aktiv. Termine werden dauerhaft in SQLite gespeichert. "
        "/reset löscht nur den Gesprächsverlauf; die Termine bleiben erhalten. "
        "In Gruppen gilt der gemeinsame Gruppenkalender.\n"
        "Befehle: /reset, /status."
    )
    reset_text = "Gesprächsverlauf gelöscht. Die Termine bleiben erhalten."
    status_prefix = "Kalender · "

    def __init__(
        self,
        engine: GemmaEngine,
        timezone,
        timezone_name: str,
        context_tokens: int,
        output_tokens: int,
        store: CalendarStore,
    ):
        self.engine = engine
        self.timezone = timezone
        self.timezone_name = timezone_name
        self.context_tokens = context_tokens
        self.output_tokens = output_tokens
        self.store = store
        self._sessions: dict = {}
        self._lock = threading.Lock()

    def get(self, key) -> CalendarSession:
        with self._lock:
            session = self._sessions.get(key)
            if session is None:
                session = CalendarSession(
                    self.engine,
                    self.timezone,
                    self.timezone_name,
                    self.context_tokens,
                    self.output_tokens,
                    self.store,
                    key,
                )
                self._sessions[key] = session
            return session

    def reset(self, key) -> None:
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


def _make_stt(config: Config) -> SttManager | None:
    if not config.parakeet_enabled or config.parakeet_python is None:
        return None
    return SttManager(
        python=config.parakeet_python,
        worker=config.parakeet_worker,
        model=config.parakeet_model,
        cache=config.parakeet_cache,
        host=config.parakeet_host,
        port=config.parakeet_port,
        start_timeout=config.parakeet_start_timeout,
        timeout=config.parakeet_timeout,
        max_bytes=config.parakeet_max_bytes,
    )


def run_calendar_intent_bot(config: Config, engine: GemmaEngine) -> None:
    store = CalendarStore(config.state_dir / "calendar.sqlite3")
    manager = CalendarIntentManager(
        engine,
        config.timezone,
        config.timezone_name,
        config.context_tokens,
        config.output_tokens,
        store,
    )
    directory = UserDirectory(config.user_labels)
    stt = _make_stt(config)
    if stt is not None and config.parakeet_preload:
        try:
            stt.ensure_started()
            log.info("Parakeet vorgeladen")
        except Exception as exc:
            log.error("Parakeet-Preload fehlgeschlagen: %s", type(exc).__name__)

    async def handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
        await _on_update(update, context, config, manager, directory, stt)

    application = Application.builder().token(config.telegram_token).build()
    application.add_handler(MessageHandler(filters.ALL, handler))
    log.info("Kalender-Intent-Experimentchat gestartet")
    try:
        application.run_polling(drop_pending_updates=True)
    finally:
        manager.close()
        if stt is not None:
            stt.close()
