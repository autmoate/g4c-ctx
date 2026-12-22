"""Summary schema, validation and deterministic formatting."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import date, datetime, time

from modules import prompts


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
    answer: str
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


def format_state_data(state: SummaryState) -> str:
    lines = [f"Notiz: {state.note or 'keine'}"]
    lines.append(
        "Offen: " + ("; ".join(state.open_points) if state.open_points else "keine")
    )
    lines.append("Termine:")
    if not state.appointments:
        lines.append("- keine")
    for item in state.ordered():
        clock = item.time.strftime("%H:%M") if item.time else "Uhrzeit offen"
        lines.append(
            f"- {item.ref} | {item.date.isoformat()} | {clock} | {item.title} | {item.owner or 'Unbekannt'}"
        )
    return "\n".join(lines)


def format_state_text(state: SummaryState) -> str:
    lines = [f"Notiz: {state.note or 'keine'}"]
    lines.append(
        "Offen: " + ("; ".join(state.open_points) if state.open_points else "keine")
    )
    lines.append("Termine:")
    if not state.appointments:
        lines.append("- keine")
    for item in state.ordered():
        clock = item.time.strftime("%H:%M") if item.time else "Uhrzeit offen"
        lines.append(
            f"- {item.ref} | {item.date.strftime('%d.%m.%Y')} | {clock} | {item.title} | {item.owner or 'Unbekannt'}"
        )
    return "\n".join(lines)


def preview_text(state: SummaryState) -> str:
    return "Vorschlag – noch nicht gespeichert\n\n" + format_state_text(state)


def committed_text(state: SummaryState) -> str:
    return "Gespeichert.\n\n" + format_state_text(state)


def unchanged_text(state: SummaryState) -> str:
    return "Keine neuen Beiträge. Aktueller Stand:\n\n" + format_state_text(state)


def preview_key(state: SummaryState, pending: list[PendingTurn]) -> tuple:
    return (
        state.version,
        prompts.PROMPT_VERSION,
        tuple(
            (
                turn.number,
                turn.when.isoformat(),
                turn.text,
                turn.answer,
                turn.speaker,
            )
            for turn in pending
        ),
    )


def _summary_user_prompt(
    state: SummaryState, pending: list[PendingTurn], now: datetime
) -> str:
    lines = [
        f"Zeitpunkt der Zusammenfassung: {prompts.format_time_anchor(now)}",
        "",
        "Bisheriger Stand:",
        format_state_data(state),
        "",
        "Neue Nutzerbeiträge seit dem letzten Stand:",
    ]
    if not pending:
        lines.append("- keine")
    for turn in pending:
        lines.append(
            f"[{turn.number}] {turn.speaker} | "
            f"{prompts.format_time_anchor(turn.when)}"
        )
        lines.append(f"Nutzer: {turn.text}")
        lines.append(f"Assistent: {turn.answer}")
    lines.append("")
    lines.append("Antworte jetzt ausschließlich mit dem JSON-Objekt.")
    return "\n".join(lines)


def generate_summary(
    engine,
    state: SummaryState,
    pending: list[PendingTurn],
    now: datetime,
    context_tokens: int,
) -> SummaryState:
    prompt = _summary_user_prompt(state, pending, now)
    max_output = prompts.SUMMARY_OUTPUT_TOKENS
    conversation = engine.new_conversation(
        system_prompt=prompts.SUMMARY_SYSTEM_PROMPT,
        max_output_tokens=max_output,
    )
    try:
        prompt_tokens = engine.prompt_tokens(conversation, prompt)
        if prompt_tokens + max_output > context_tokens:
            raise SummaryError(
                "Der Zusammenfassungs-Prompt überschreitet das Kontextlimit."
            )
        try:
            generated = engine.send(
                conversation, prompt, max_output_tokens=max_output
            )
        except Exception as exc:
            raise SummaryError("Die Zusammenfassung konnte nicht erzeugt werden.") from exc
    finally:
        engine.close_conversation(conversation)
    if generated.truncated:
        raise SummaryError(
            "Die Zusammenfassung hat das Ausgabelimit erreicht und wurde nicht übernommen."
        )
    return parse_and_apply(generated.text, state, pending)


def _json_object(raw: str) -> dict:
    text = (raw or "").strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[1] if "\n" in text else ""
        if text.rstrip().endswith("```"):
            text = text.rstrip()[:-3]
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end < start:
        raise SummaryError("Die Modellantwort enthält kein JSON-Objekt.")
    try:
        value = json.loads(text[start : end + 1])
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
    clean = value.strip()
    if len(clean) > limit:
        raise SummaryError(f"{label} ist zu lang.")
    return clean


def _parse_date(value, label: str) -> date:
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        raise SummaryError(f"{label} ist kein gültiges Datum.")
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise SummaryError(f"{label} ist kein gültiges Datum.") from exc


def _parse_clock(value, label: str) -> time | None:
    if value in (None, ""):
        return None
    if not isinstance(value, str) or not re.fullmatch(r"\d{2}:\d{2}", value):
        raise SummaryError(f"{label} ist keine gültige Uhrzeit.")
    try:
        return time.fromisoformat(value)
    except ValueError as exc:
        raise SummaryError(f"{label} ist keine gültige Uhrzeit.") from exc


def _operation(value) -> str:
    if not isinstance(value, str):
        raise SummaryError("vorgang fehlt.")
    op = value.strip().lower()
    if op in {"neu", "new", "create"}:
        return "neu"
    if op in {"aendern", "ändern", "verschieben", "update", "move"}:
        return "aendern"
    if op in {"absage", "absagen", "loeschen", "löschen", "delete", "cancel"}:
        return "absage"
    raise SummaryError("Unbekannter Vorgang.")


def parse_and_apply(
    raw: str, state: SummaryState, pending: list[PendingTurn]
) -> SummaryState:
    payload = _json_object(raw)
    note = _clean_text(payload.get("notiz", ""), "notiz", 600)
    open_raw = payload.get("offen", [])
    if not isinstance(open_raw, list):
        raise SummaryError("offen ist keine Liste.")
    open_points = tuple(_clean_text(item, "offen", 200) for item in open_raw)
    if len(open_points) > 20:
        raise SummaryError("offen enthält zu viele Einträge.")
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
    for change in changes:
        if not isinstance(change, dict):
            raise SummaryError("Eine Änderung ist kein Objekt.")
        source = _int(change.get("quelle"), "quelle")
        if source < 1 or source > source_count:
            raise SummaryError("quelle verweist auf keinen Nutzerbeitrag.")
        op = _operation(change.get("vorgang"))
        if op == "neu":
            title = _clean_text(change.get("titel"), "titel", 200)
            if not title:
                raise SummaryError("Neue Termine brauchen einen Titel.")
            day = _parse_date(change.get("datum"), "datum")
            clock = _parse_clock(change.get("uhrzeit"), "uhrzeit")
            ref = f"T{next_ref}"
            next_ref += 1
            owner = pending[source - 1].speaker
            appointments[ref] = Appointment(ref, title, day, clock, source, owner)
            created.add(ref)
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
            continue
        changed = False
        title = old.title
        day = old.date
        clock = old.time
        if "titel" in change:
            title = _clean_text(change.get("titel"), "titel", 200)
            if not title:
                raise SummaryError("titel darf nicht leer sein.")
            changed = True
        if "datum" in change:
            day = _parse_date(change.get("datum"), "datum")
            changed = True
        if "uhrzeit" in change:
            clock = _parse_clock(change.get("uhrzeit"), "uhrzeit")
            changed = True
        if not changed:
            raise SummaryError("Eine Änderung enthält keine Änderung.")
        appointments[ref] = Appointment(ref, title, day, clock, source, old.owner)
    ordered = tuple(sorted(appointments.values(), key=lambda item: item.sort_key()))
    return SummaryState(
        note=note,
        open_points=open_points,
        appointments=ordered,
        next_ref=next_ref,
        version=state.version + 1,
    )
