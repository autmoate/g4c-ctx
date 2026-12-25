"""Summary schema, validation and deterministic formatting."""
from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from datetime import date, datetime, time

from modules import prompts
from modules.dates import DateWindow
from modules.formatting import plain_telegram_text

log = logging.getLogger("g4c_ctx.summary")

_REQUEST_START = re.compile(
    r"^\s*(?:kannst|könntest|würdest|bitte|trag|trage|tragt|notier|notiere|"
    r"eintragen|eintrag|verschieb|verschiebe|absag|absage|"
    r"erinner|erinnere|speicher|speichere)\b",
    re.IGNORECASE,
)
_ADVICE_START = re.compile(
    r"^\s*(?:was|wann|wo|wer|wie|welche\w*|warum|wieso|weshalb|"
    r"hast|habe|hat|hatte|ist|sind|war|waren|gibt|muss|müsste|"
    r"soll|sollte|darf|dürfte|kann|könnte|würde|bin|bist|wirst)\b",
    re.IGNORECASE,
)
_ACTION_CUE = re.compile(
    r"(?i)\b(?:bitte|eintrag\w*|notier\w*|speicher\w*|trag\w*|"
    r"verschieb\w*|absag\w*|stornier\w*)\b"
)
_TEMPORAL_CUE = re.compile(
    r"(?i)(?:"
    r"\b(?:heute|morgen|übermorgen|gestern|jetzt|gleich|später|früher|"
    r"montag|dienstag|mittwoch|donnerstag|freitag|samstag|sonntag|sonnabend|"
    r"wochenende|januar|februar|märz|maerz|april|mai|juni|juli|august|"
    r"september|oktober|november|dezember)\b"
    r"|\b(?:nächste|naechste|kommende|diese|dieser|dieses|enden)\w*\s+"
    r"(?:woche|monat|jahr|tag|nacht|abend|morgen|montag|dienstag|mittwoch|"
    r"donnerstag|freitag|samstag|sonntag)\b"
    r"|\bin\s+\d+\s*(?:minute\w*|stunde\w*|tag\w*|woche\w*|monat\w*|jahr\w*)\b"
    r"|\bam\s+\d{1,2}\.?(?:\s|$)"
    r"|\bum\s+\d{1,2}(?:[:.]\d{2})?(?:\s*uhr)?\b"
    r"|\bum\s+(?:halb|viertel|ein(?:s|em|en|er)?|zwei|drei|vier|fünf|sechs|"
    r"sieben|acht|neun|zehn|elf|zwölf)\b"
    r"|\b\d{1,2}\s*uhr\b"
    r"|\b\d{1,2}:\d{2}\b"
    r"|\b(?:halb|viertel)\s+(?:eins|zwei|drei|vier|fünf|sechs|sieben|acht|"
    r"neun|zehn|elf|zwölf)\b"
    r"|\b\d{1,2}\.\d{1,2}\.?(?:\d{2,4})?"
    r"|\b\d{4}-\d{2}-\d{2}\b"
    r")"
)
_CANCEL_CUE = re.compile(
    r"(?i)(?:"
    r"\babsag\w*|\babgesagt\b|\bfällt\s+aus\b|\bfaellt\s+aus\b|"
    r"\bausfall\w*|\bentfällt\b|\bentfaellt\b|\bgestrichen\b|"
    r"\bstornier\w*|\bcancel\w*|\bnicht\s+statt\b|"
    r"\bbrauche\s+ich\s+nicht\b|\bkann\s+weg\b|"
    r"\bsag\w*(?:\s+\w+){0,4}\s+ab\b"
    r")"
)
_TITLE_CHANGE_CUE = re.compile(
    r"(?i)\b(?:umbenenn\w*|heißt|heisst|nenne|nennst|genannt|titel)\b"
)
_GREETING_ONLY = re.compile(
    r"(?i)^\s*(?:guten\s+morgen|guten\s+tag|guten\s+abend|hallo|hi|hey|moin)"
    r"\b[!. ]*$"
)
_CLOCK_CUE = re.compile(
    r"(?i)(?:"
    r"\b\d{1,2}:\d{2}\b|"
    r"\b\d{1,2}\s*uhr\b|"
    r"\bum\s+\d{1,2}(?:[:.]\d{2})?\b|"
    r"\bum\s+(?:halb|viertel|ein(?:s|em|en|er)?|zwei|drei|vier|fünf|"
    r"sechs|sieben|acht|neun|zehn|elf|zwölf)\b|"
    r"\b(?:halb|viertel)\s+(?:eins|zwei|drei|vier|fünf|sechs|sieben|"
    r"acht|neun|zehn|elf|zwölf)\b|"
    r"\b(?:zehn|neun|acht|sieben|sechs|fünf|vier|drei|zwei|eins)\b"
    r")"
)
_DATE_TITLE = re.compile(
    r"^\s*(?:\d{1,2}\.\d{1,2}\.(?:\d{2,4})?|\d{4}-\d{1,2}-\d{1,2})\s*$"
)
class SummaryError(RuntimeError):
    pass


@dataclass(frozen=True)
class Appointment:
    ref: str
    title: str
    date: date
    time: time | None
    source: int
    owner: str = ""

    def sort_key(self):
        return (
            self.date,
            self.time is None,
            self.time or time(0, 0),
            self.title.casefold(),
            self.ref,
        )


@dataclass(frozen=True)
class SummaryState:
    note: str = ""
    open_points: tuple[str, ...] = ()
    appointments: tuple[Appointment, ...] = ()
    next_ref: int = 1
    version: int = 0

    def ordered(self) -> tuple[Appointment, ...]:
        return tuple(sorted(self.appointments, key=lambda item: item.sort_key()))


@dataclass(frozen=True)
class PendingTurn:
    number: int
    when: datetime
    text: str
    speaker: str = "du"


@dataclass(frozen=True)
class SummaryPreview:
    key: tuple
    state: SummaryState


@dataclass(frozen=True)
class SummaryResult:
    text: str
    state: SummaryState
    generated: bool
    committed: bool


def _format_state(
    state: SummaryState,
    *,
    data: bool,
    refs: bool,
    from_date: date | None = None,
    include_owner: bool = False,
) -> str:
    lines = ["Termine:"]
    appointments = state.ordered()
    if from_date is not None:
        appointments = tuple(
            item for item in appointments if item.date >= from_date
        )
    if not appointments:
        lines.append("- keine")
    for item in appointments:
        clock = item.time.strftime("%H:%M") if item.time else "Ganztägig"
        day = item.date.isoformat() if data else item.date.strftime("%d.%m.%Y")
        if refs:
            lines.append(
                f"- {item.ref} | {day} | {clock} | {item.title} | "
                f"{item.owner or 'Unbekannt'}"
            )
            continue
        owner = f" ({item.owner})" if include_owner and item.owner else ""
        lines.append(f"• {day}, {clock}: {item.title}{owner}")
    return "\n".join(lines)

def format_state_data(
    state: SummaryState, *, from_date: date | None = None
) -> str:
    return _format_state(
        state, data=True, refs=True, from_date=from_date
    )


def format_state_text(
    state: SummaryState,
    *,
    from_date: date | None = None,
    include_owner: bool = False,
) -> str:
    return _format_state(
        state,
        data=False,
        refs=False,
        from_date=from_date,
        include_owner=include_owner,
    )


def format_window(
    state: SummaryState, window: DateWindow, *, include_owner: bool = False
) -> str:
    appointments = [
        item for item in state.ordered() if window.contains(item.date)
    ]
    if not appointments:
        return (
            f"Für {window.label} ({window.range_text()}) sind keine "
            "Termine gespeichert."
        )
    lines = [f"Termine für {window.label} ({window.range_text()}):"]
    current = None
    for item in appointments:
        if item.date != current:
            lines.extend(["", item.date.strftime("%d.%m.%Y")])
            current = item.date
        clock = f"{item.time:%H:%M} Uhr: " if item.time else "Ganztägig: "
        owner = f" ({item.owner})" if include_owner and item.owner else ""
        lines.append(f"• {clock}{item.title}{owner}")
    return plain_telegram_text("\n".join(lines))


def preview_text(
    state: SummaryState, *, from_date: date | None = None
) -> str:
    return "Vorschlag – noch nicht gespeichert\n\n" + format_state_text(
        state, from_date=from_date
    )


def committed_text(
    state: SummaryState, *, from_date: date | None = None
) -> str:
    return "Gespeichert.\n\n" + format_state_text(
        state, from_date=from_date
    )


def unchanged_text(
    state: SummaryState, *, from_date: date | None = None
) -> str:
    return "Keine neuen Beiträge. Aktueller Stand:\n\n" + format_state_text(
        state, from_date=from_date
    )


def preview_key(state: SummaryState, pending: list[PendingTurn]) -> tuple:
    return (
        state.version,
        prompts.PROMPT_VERSION,
        tuple(
            (
                turn.number,
                turn.when.isoformat(),
                turn.text,
                turn.speaker,
            )
            for turn in pending
        ),
    )


def _summary_user_prompt(
    state: SummaryState,
    pending: list[PendingTurn],
    now: datetime,
    *,
    compact: bool = False,
) -> str:
    lines = [
        f"Zeitpunkt der Zusammenfassung: {prompts.format_time_anchor(now)}",
    ]
    hints = prompts.format_day_month_hints(
        [turn.text for turn in pending], now
    )
    if hints:
        lines.append(hints)
    lines.extend(
        [
            "",
            "Bisheriger Stand:",
            format_state_data(state, from_date=now.date()),
            "",
            "Neue Nutzerbeiträge seit dem letzten Stand:",
        ]
    )
    if not pending:
        lines.append("- keine")
    for turn in pending:
        lines.append(
            f"[{turn.number}] {turn.speaker} | "
            f"{prompts.format_time_anchor(turn.when)}"
        )
        lines.append(f"Nutzer: {turn.text}")
    if compact:
        lines.append("")
        lines.append(prompts.SUMMARY_COMPACT_NOTE)
    lines.append("")
    lines.append("Antworte jetzt ausschließlich mit dem JSON-Objekt.")
    return "\n".join(lines)


def _generate_once(
    engine,
    prompt: str,
    schema: dict,
    max_output: int,
    context_tokens: int,
    state: SummaryState,
    pending: list[PendingTurn],
    now: datetime,
) -> SummaryState:
    conversation = engine.new_conversation(
        system_prompt=prompts.SUMMARY_SYSTEM_PROMPT,
        max_output_tokens=max_output,
        constrained_json=True,
    )
    try:
        prompt_tokens = engine.prompt_tokens(conversation, prompt)
        if prompt_tokens + max_output > context_tokens:
            raise SummaryError(
                "Der Zusammenfassungs-Prompt überschreitet das Kontextlimit."
            )
        try:
            generated = engine.send(
                conversation,
                prompt,
                max_output_tokens=max_output,
                response_schema=schema,
            )
        except Exception as exc:
            raise SummaryError(
                "Die Zusammenfassung konnte nicht erzeugt werden "
                f"({type(exc).__name__})."
            ) from exc
    finally:
        engine.close_conversation(conversation)
    if generated.truncated:
        raise SummaryError(
            "Die Zusammenfassung hat das Ausgabelimit "
            f"({generated.output_tokens} Token) erreicht und wurde nicht übernommen."
        )
    return parse_and_apply(generated.text, state, pending, now=now)


def generate_summary(
    engine,
    state: SummaryState,
    pending: list[PendingTurn],
    now: datetime,
    context_tokens: int,
) -> SummaryState:
    refs = tuple(
        item.ref for item in state.appointments if item.date >= now.date()
    )
    attempts = (
        (False, prompts.SUMMARY_OUTPUT_TOKENS),
        (True, prompts.SUMMARY_RETRY_OUTPUT_TOKENS),
    )
    last_error: SummaryError | None = None
    for attempt, (compact, max_output) in enumerate(attempts, start=1):
        schema = prompts.summary_schema(
            len(pending), refs, compact=compact
        )
        prompt = _summary_user_prompt(
            state, pending, now, compact=compact
        )
        try:
            return _generate_once(
                engine,
                prompt,
                schema,
                max_output,
                context_tokens,
                state,
                pending,
                now,
            )
        except SummaryError as exc:
            last_error = exc
            log.warning(
                "Zusammenfassungsversuch %d fehlgeschlagen: %s",
                attempt,
                exc,
            )
            if "Kontextlimit" in str(exc):
                raise
    if last_error is None:
        raise SummaryError("Die Zusammenfassung konnte nicht erzeugt werden.")
    raise last_error


def _json_object(raw: str) -> dict:
    try:
        value = json.loads((raw or "").strip())
    except (json.JSONDecodeError, TypeError) as exc:
        raise SummaryError("Die Modellantwort ist kein gültiges JSON.") from exc
    if not isinstance(value, dict):
        raise SummaryError("Die Modellantwort ist kein JSON-Objekt.")
    return value


def _int(value, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise SummaryError(f"{label} ist keine Ganzzahl.")
    return value


def _clean_text(value, label: str, limit: int) -> str:
    if not isinstance(value, str):
        raise SummaryError(f"{label} ist kein Text.")
    clean = " ".join(value.split())
    if len(clean) > limit:
        raise SummaryError(f"{label} ist zu lang.")
    return clean


def _source_text(value: str) -> str:
    return (value or "").strip()


def _has_clock(source: str) -> bool:
    return bool(_CLOCK_CUE.search(_source_text(source)))


def _allowed_change(source: str, op: str) -> bool:
    text = _source_text(source)
    if not text or _GREETING_ONLY.fullmatch(text):
        return False
    if "?" in text:
        if _ADVICE_START.match(text):
            return False
        if not (_REQUEST_START.match(text) or _ACTION_CUE.search(text)):
            return False
    if op == "neu":
        return bool(_TEMPORAL_CUE.search(text))
    if op == "aendern":
        return bool(
            _TEMPORAL_CUE.search(text) or _TITLE_CHANGE_CUE.search(text)
        )
    if op == "absage":
        return bool(_CANCEL_CUE.search(text))
    return False


def _parse_date(
    value, label: str, *, now: datetime | None = None
) -> date:
    try:
        parsed = date.fromisoformat(value)
    except (TypeError, ValueError) as exc:
        raise SummaryError(f"{label} ist kein gültiges Datum.") from exc
    if now is not None and not (now.year - 5 <= parsed.year <= now.year + 10):
        raise SummaryError(f"{label} liegt außerhalb des erwarteten Jahres.")
    return parsed


def _parse_clock(value, label: str) -> time | None:
    if value in (None, ""):
        return None
    try:
        return time.fromisoformat(value)
    except (TypeError, ValueError) as exc:
        raise SummaryError(f"{label} ist keine gültige Uhrzeit.") from exc


def _operation(value) -> str:
    op = value.strip().lower() if isinstance(value, str) else ""
    if op == "neu":
        return "neu"
    if op == "verschieben":
        return "aendern"
    if op == "absage":
        return "absage"
    raise SummaryError("Unbekannter Vorgang.")


def parse_and_apply(
    raw: str,
    state: SummaryState,
    pending: list[PendingTurn],
    *,
    now: datetime | None = None,
) -> SummaryState:
    payload = _json_object(raw)
    changes = payload.get("aenderungen", [])
    if not isinstance(changes, list):
        raise SummaryError("aenderungen ist keine Liste.")
    if len(changes) > 50:
        raise SummaryError("aenderungen enthält zu viele Einträge.")
    source_count = len(pending)
    appointments = {item.ref: item for item in state.appointments}
    touched: set[str] = set()
    created: set[str] = set()
    next_ref = state.next_ref
    applied = 0
    skipped = 0
    for change in changes:
        if not isinstance(change, dict):
            raise SummaryError("Eine Änderung ist kein Objekt.")
        source = _int(change.get("quelle"), "quelle")
        if source < 1 or source > source_count:
            raise SummaryError("quelle verweist auf keinen Nutzerbeitrag.")
        source_text = pending[source - 1].text
        op = _operation(change.get("vorgang"))
        if not _allowed_change(source_text, op):
            skipped += 1
            log.info(
                "Zusammenfassungs-Änderung ohne passenden Terminbezug ignoriert."
            )
            continue
        if op == "neu":
            title = _clean_text(change.get("titel"), "titel", 200)
            if not title:
                raise SummaryError("Neue Termine brauchen einen Titel.")
            if _DATE_TITLE.fullmatch(title):
                raise SummaryError(
                    "Ein Termin braucht einen Anlass als Titel, nicht nur ein Datum."
                )
            day = _parse_date(change.get("datum"), "datum", now=now)
            clock = (
                _parse_clock(change.get("uhrzeit"), "uhrzeit")
                if _has_clock(source_text)
                else None
            )
            if any(
                item.date == day
                and item.time == clock
                and item.title.casefold() == title.casefold()
                for item in appointments.values()
            ):
                log.info("Doppelten Termin ignoriert.")
                continue
            ref = f"T{next_ref}"
            next_ref += 1
            owner = pending[source - 1].speaker
            appointments[ref] = Appointment(ref, title, day, clock, source, owner)
            created.add(ref)
            applied += 1
            continue
        ref = change.get("referenz")
        if not isinstance(ref, str) or not re.fullmatch(r"T[1-9]\d*", ref):
            raise SummaryError("referenz fehlt oder ist ungültig.")
        if ref not in appointments:
            raise SummaryError("referenz verweist auf keinen bestehenden Termin.")
        if ref in created:
            raise SummaryError("referenz verweist auf einen neu angelegten Termin.")
        if ref in touched:
            raise SummaryError("Ein Termin wurde mehrfach geändert.")
        touched.add(ref)
        old = appointments[ref]
        if op == "absage":
            del appointments[ref]
            applied += 1
            continue
        changed = False
        title = old.title
        day = old.date
        clock = old.time
        if "titel" in change:
            title = _clean_text(change.get("titel"), "titel", 200)
            if not title:
                raise SummaryError("titel darf nicht leer sein.")
            if _DATE_TITLE.fullmatch(title):
                raise SummaryError(
                    "Ein Termin braucht einen Anlass als Titel, nicht nur ein Datum."
                )
            changed = True
        if "datum" in change:
            day = _parse_date(change.get("datum"), "datum", now=now)
            changed = True
        if "uhrzeit" in change and _has_clock(source_text):
            clock = _parse_clock(change.get("uhrzeit"), "uhrzeit")
            changed = True
        if not changed:
            raise SummaryError("Eine Änderung enthält keine Änderung.")
        appointments[ref] = Appointment(ref, title, day, clock, source, old.owner)
        applied += 1
    if skipped and not applied:
        raise SummaryError(
            "Die Zusammenfassung enthielt keine gültigen Terminänderungen."
        )
    ordered = tuple(sorted(appointments.values(), key=lambda item: item.sort_key()))
    return SummaryState(
        appointments=ordered,
        next_ref=next_ref,
        version=state.version + 1,
    )
