"""Deterministic normalization of structured local Duckling time results."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone, tzinfo

CALENDAR_UNITS = {"month", "year"}
ROUNDING_TOLERANCE_SECONDS = 90


@dataclass
class TimeResult:
    status: str
    due_utc: datetime | None = None
    local: datetime | None = None
    reason: str = ""
    candidates: list[dict] = field(default_factory=list)


def _time_items(raw):
    items = []
    for item in raw or []:
        if not isinstance(item, dict):
            continue
        value = item.get("value")
        body = item.get("body")
        if not isinstance(value, dict) or not isinstance(body, str):
            continue
        value_type = value.get("type")
        if value_type == "value":
            source = value
            when_raw = source.get("value")
        elif value_type == "interval":
            source = value.get("from")
            if not isinstance(source, dict):
                continue
            when_raw = source.get("value")
        else:
            continue
        try:
            when = datetime.fromisoformat(when_raw)
        except (TypeError, ValueError):
            continue
        if when.tzinfo is None:
            continue
        items.append({
            "body": body,
            "dim": "time",
            "kind": value_type,
            "grain": source.get("grain", ""),
            "value": when,
            "wall": when.replace(tzinfo=None),
            "raw": item,
        })
    return items


def _duration_items(raw):
    items = []
    for item in raw or []:
        if not isinstance(item, dict):
            continue
        value = item.get("value")
        body = item.get("body")
        if not isinstance(value, dict) or not isinstance(body, str):
            continue
        normalized = value.get("normalized")
        if not isinstance(normalized, dict):
            continue
        if normalized.get("unit") != "second":
            continue
        seconds = normalized.get("value")
        if type(seconds) is not int or seconds <= 0:
            continue
        unit = str(value.get("unit") or "").casefold()
        items.append({
            "body": body,
            "dim": "duration",
            "seconds": seconds,
            "unit": unit,
            "calendar": unit in CALENDAR_UNITS,
            "raw": item,
        })
    return items


def _wall_state(wall: datetime, zone: tzinfo) -> str:
    first = wall.replace(tzinfo=zone, fold=0)
    second = wall.replace(tzinfo=zone, fold=1)
    first_round = first.astimezone(timezone.utc).astimezone(zone).replace(tzinfo=None)
    second_round = second.astimezone(timezone.utc).astimezone(zone).replace(tzinfo=None)
    if first_round != wall and second_round != wall:
        return "invalid"
    if first.utcoffset() != second.utcoffset():
        return "ambiguous"
    return "ok"


def _dedupe(items):
    result = []
    seen = set()
    for item in items:
        key = (item["wall"], item["grain"], item["value"].utcoffset())
        if key in seen:
            continue
        seen.add(key)
        result.append(item)
    return result


def _alternative_dates(item) -> set:
    value = item.get("raw", {}).get("value")
    alternatives = value.get("values") if isinstance(value, dict) else None
    dates = set()
    for alternative in alternatives or []:
        if not isinstance(alternative, dict):
            continue
        source = alternative
        if alternative.get("type") == "interval":
            source = alternative.get("from")
            if not isinstance(source, dict):
                continue
        try:
            when = datetime.fromisoformat(source.get("value"))
        except (TypeError, ValueError):
            continue
        if when.tzinfo is not None:
            dates.add(when.date())
    return dates


def _forward_duration(time_item, duration, base: datetime, zone: tzinfo) -> bool:
    seconds = duration["seconds"]
    base_utc = base.astimezone(timezone.utc)
    utc_delta = (
        time_item["value"].astimezone(timezone.utc) - base_utc
    ).total_seconds()
    if utc_delta >= 0 and abs(utc_delta - seconds) <= ROUNDING_TOLERANCE_SECONDS:
        return True
    base_wall = base.astimezone(zone).replace(tzinfo=None)
    wall_delta = (time_item["wall"] - base_wall).total_seconds()
    return (
        wall_delta >= 0
        and abs(wall_delta - seconds) <= ROUNDING_TOLERANCE_SECONDS
    )


def _duration_match(time_item, durations) -> str | None:
    if time_item.get("kind") != "value":
        return None
    body = time_item["body"].strip().casefold()
    for duration in durations:
        duration_body = duration["body"].strip().casefold()
        if not duration_body:
            continue
        if duration_body == body:
            return "same"
        if duration_body in body:
            return "embedded"
    return None


def _single_time(item, zone: tzinfo, base: datetime) -> TimeResult:
    if item["grain"] in {"day", "week", "month", "year"}:
        return TimeResult("incomplete", reason="Tagesangabe ohne Uhrzeit", candidates=[item["raw"]])
    state = _wall_state(item["wall"], zone)
    if state == "invalid":
        return TimeResult("invalid", reason="nicht existente lokale Uhrzeit", candidates=[item["raw"]])
    if state == "ambiguous":
        return TimeResult("ambiguous", reason="mehrdeutige lokale Uhrzeit", candidates=[item["raw"]])
    due = item["value"].astimezone(timezone.utc)
    if due < base.astimezone(timezone.utc):
        return TimeResult("invalid", reason="Zeitpunkt liegt in der Vergangenheit", candidates=[item["raw"]])
    return TimeResult("resolved", due_utc=due, local=due.astimezone(zone), candidates=[item["raw"]])


def resolve(raw_time, raw_duration, base: datetime, zone: tzinfo) -> TimeResult:
    times = _dedupe(_time_items(raw_time))
    durations = _duration_items(raw_duration)
    if not times:
        if len(durations) == 1:
            duration = durations[0]
            if duration["calendar"]:
                return TimeResult(
                    "ambiguous",
                    reason="Kalenderdauer ohne eindeutigen Zeitpunkt",
                    candidates=[duration["raw"]],
                )
            due = base.astimezone(timezone.utc) + timedelta(seconds=duration["seconds"])
            return TimeResult(
                "resolved",
                due_utc=due,
                local=due.astimezone(zone),
                reason="Dauer ab Nachrichtenzeit",
                candidates=[duration["raw"]],
            )
        if len(durations) > 1:
            return TimeResult(
                "ambiguous",
                reason="mehrere Dauern ohne eindeutigen Zeitpunkt",
                candidates=[x["raw"] for x in durations],
            )
        return TimeResult("missing", reason="keine Zeitangabe")
    if len(times) == 1:
        item = times[0]
        match = _duration_match(item, durations)
        if match == "same":
            return TimeResult(
                "ambiguous",
                reason="Zeitangabe ohne eindeutigen Bezug",
                candidates=[item["raw"], *[x["raw"] for x in durations]],
            )
        if match == "embedded" and len(durations) == 1:
            duration = durations[0]
            if not duration["calendar"] and _forward_duration(
                item, duration, base, zone
            ):
                due = base.astimezone(timezone.utc) + timedelta(
                    seconds=duration["seconds"]
                )
                return TimeResult(
                    "resolved",
                    due_utc=due,
                    local=due.astimezone(zone),
                    reason="Dauer ab Nachrichtenzeit",
                    candidates=[item["raw"], duration["raw"]],
                )
        if len(durations) > 1:
            return TimeResult(
                "ambiguous",
                reason="mehrere Dauern ohne eindeutigen Zeitpunkt",
                candidates=[item["raw"], *[x["raw"] for x in durations]],
            )
        return _single_time(item, zone, base)
    days = [x for x in times if x["grain"] in {"day", "week", "month", "year"}]
    clocks = [x for x in times if x["grain"] in {"hour", "minute", "second"}]
    if len(days) == 1 and len(clocks) == 1:
        if len(_alternative_dates(clocks[0])) > 1:
            return TimeResult(
                "ambiguous",
                reason="Uhrzeitfragment enthält zusätzliche Datumsinformation",
                candidates=[x["raw"] for x in times],
            )
        wall = datetime.combine(days[0]["value"].date(), clocks[0]["wall"].time())
        state = _wall_state(wall, zone)
        candidates = [x["raw"] for x in times]
        if state == "invalid":
            return TimeResult("invalid", reason="nicht existente lokale Uhrzeit", candidates=candidates)
        if state == "ambiguous":
            return TimeResult("ambiguous", reason="mehrdeutige lokale Uhrzeit", candidates=candidates)
        due = wall.replace(tzinfo=zone).astimezone(timezone.utc)
        if due < base.astimezone(timezone.utc):
            return TimeResult("invalid", reason="Zeitpunkt liegt in der Vergangenheit", candidates=candidates)
        return TimeResult(
            "resolved",
            due_utc=due,
            local=due.astimezone(zone),
            reason="Tag und Uhrzeit kombiniert",
            candidates=candidates,
        )
    return TimeResult(
        "ambiguous",
        reason="mehrere unterschiedliche Zeitangaben",
        candidates=[x["raw"] for x in times],
    )


def bodies(result: TimeResult) -> list[str]:
    return [
        item.get("body", "")
        for item in result.candidates
        if isinstance(item, dict) and item.get("body")
    ]
