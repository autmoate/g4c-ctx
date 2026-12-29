"""Local timer time handling with explicit UTC storage."""
from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone as dt_timezone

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
MAX_DAYS = 366 * 5
MAX_MINUTES = MAX_DAYS * 24 * 60


class TimerTimeError(ValueError):
    pass


def parse_date(value) -> date:
    if not isinstance(value, str):
        raise TimerTimeError("Das Datum fehlt.")
    try:
        if "." in value:
            return datetime.strptime(value, "%d.%m.%Y").date()
        return date.fromisoformat(value)
    except ValueError as exc:
        raise TimerTimeError("Das Datum ist ungültig.") from exc


def parse_time(value) -> time:
    if not isinstance(value, str):
        raise TimerTimeError("Die Uhrzeit fehlt.")
    try:
        return time.fromisoformat(value)
    except ValueError as exc:
        raise TimerTimeError("Die Uhrzeit ist ungültig.") from exc


def resolve_local(day: date, clock: time, tz) -> datetime:
    naive = datetime.combine(day, clock.replace(tzinfo=None))
    first = naive.replace(tzinfo=tz, fold=0)
    second = naive.replace(tzinfo=tz, fold=1)
    first_utc = first.astimezone(dt_timezone.utc)
    second_utc = second.astimezone(dt_timezone.utc)
    first_back = first_utc.astimezone(tz).replace(tzinfo=None)
    second_back = second_utc.astimezone(tz).replace(tzinfo=None)
    if first.utcoffset() == second.utcoffset():
        return first_utc
    if first_back == naive and second_back == naive:
        raise TimerTimeError(
            "Diese lokale Uhrzeit ist bei der Zeitumstellung mehrdeutig."
        )
    raise TimerTimeError(
        "Diese lokale Uhrzeit existiert bei der Zeitumstellung nicht."
    )


def _check_range(day: date, today: date) -> None:
    if not (today - timedelta(days=MAX_DAYS) <= day <= today + timedelta(days=MAX_DAYS)):
        raise TimerTimeError("Das Datum liegt außerhalb des zulässigen Bereichs.")


def absolute_due(day: date, clock: time, tz, now: datetime) -> datetime:
    local_today = now.astimezone(tz).date()
    _check_range(day, local_today)
    due = resolve_local(day, clock, tz)
    if due <= now.astimezone(dt_timezone.utc):
        raise TimerTimeError("Dieser Zeitpunkt liegt in der Vergangenheit.")
    return due


def relative_due(minutes: int, now: datetime) -> datetime:
    if type(minutes) is not int or minutes <= 0 or minutes > MAX_MINUTES:
        raise TimerTimeError("Der Zeitabstand ist ungültig.")
    return now.astimezone(dt_timezone.utc) + timedelta(minutes=minutes)


def utc_text(value: datetime) -> str:
    return value.astimezone(dt_timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_utc_text(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(
        dt_timezone.utc
    )


def _day_label(day: date, today: date) -> str:
    delta = (day - today).days
    if delta == 0:
        return "heute"
    if delta == 1:
        return "morgen"
    if delta == 2:
        return "übermorgen"
    return f"{day:%d.%m.%Y}"


def format_label(due: datetime, tz, now: datetime) -> str:
    local = due.astimezone(tz)
    return f"{_day_label(local.date(), now.astimezone(tz).date())}, {local:%H:%M} Uhr"


def format_stamp(due: datetime, tz) -> str:
    return f"{due.astimezone(tz):%d.%m.%Y %H:%M}"


def local_day_bounds(now: datetime, tz, offset_days: int = 0) -> tuple[datetime, datetime]:
    local_day = now.astimezone(tz).date() + timedelta(days=offset_days)
    start = resolve_local(local_day, time.min, tz)
    end = resolve_local(local_day + timedelta(days=1), time.min, tz)
    return start, end


def rolling_bounds(now: datetime, days: int) -> tuple[datetime, datetime]:
    start = now.astimezone(dt_timezone.utc)
    return start, start + timedelta(days=days)


def format_now(now: datetime, tz) -> tuple[str, str, str, str]:
    local = now.astimezone(tz)
    today = local.date()
    return (
        f"{WEEKDAYS[local.weekday()]}, {local:%d.%m.%Y}, {local:%H:%M} Uhr",
        (today + timedelta(days=1)).isoformat(),
        (today + timedelta(days=2)).isoformat(),
        local.tzname() or "lokal",
    )
