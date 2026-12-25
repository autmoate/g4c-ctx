"""Small deterministic date windows for plain calendar listing queries."""
from __future__ import annotations

import calendar
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta


@dataclass(frozen=True)
class DateWindow:
    start: date
    end: date
    label: str

    def contains(self, day: date) -> bool:
        return self.start <= day <= self.end

    def range_text(self) -> str:
        if self.start == self.end:
            return self.start.strftime("%d.%m.%Y")
        if self.start.year == self.end.year:
            return (
                f"{self.start.strftime('%d.%m.')}–"
                f"{self.end.strftime('%d.%m.%Y')}"
            )
        return (
            f"{self.start.strftime('%d.%m.%Y')}–"
            f"{self.end.strftime('%d.%m.%Y')}"
        )


_MONTH_NAMES = {
    1: "Januar",
    2: "Februar",
    3: "März",
    4: "April",
    5: "Mai",
    6: "Juni",
    7: "Juli",
    8: "August",
    9: "September",
    10: "Oktober",
    11: "November",
    12: "Dezember",
}
_MONTHS = {name.casefold(): number for number, name in _MONTH_NAMES.items()}
_MONTHS["maerz"] = 3


def _month_window(year: int, month: int, label: str) -> DateWindow:
    last = calendar.monthrange(year, month)[1]
    return DateWindow(date(year, month, 1), date(year, month, last), label)


def _week_window(day: date, offset: int, label: str) -> DateWindow:
    monday = day - timedelta(days=day.weekday()) + timedelta(weeks=offset)
    return DateWindow(monday, monday + timedelta(days=6), label)


def _weekend_window(day: date, offset: int, label: str) -> DateWindow:
    monday = day - timedelta(days=day.weekday()) + timedelta(weeks=offset)
    return DateWindow(monday + timedelta(days=5), monday + timedelta(days=6), label)


def _shift_month(day: date, offset: int, label: str) -> DateWindow:
    index = day.year * 12 + day.month - 1 + offset
    return _month_window(index // 12, index % 12 + 1, label)


def detect_window(text: str, now: datetime) -> DateWindow | None:
    if now.tzinfo is None:
        raise ValueError("Zeitfenster benötigen eine Zeitzone.")
    clean = (text or "").casefold()
    clean = re.sub(r"\bguten\s+morgen\b", " ", clean)
    today = now.date()
    if re.search(r"\b(?:vorgestern)\b", clean):
        day = today - timedelta(days=2)
        return DateWindow(day, day, "vorgestern")
    if re.search(r"\b(?:übermorgen|uebermorgen)\b", clean):
        day = today + timedelta(days=2)
        return DateWindow(day, day, "übermorgen")
    if re.search(r"\b(?:gestern)\b", clean):
        day = today - timedelta(days=1)
        return DateWindow(day, day, "gestern")
    if re.search(r"\b(?:morgen)\b", clean):
        day = today + timedelta(days=1)
        return DateWindow(day, day, "morgen")
    if re.search(r"\b(?:heute)\b", clean):
        return DateWindow(today, today, "heute")
    if re.search(r"\b(?:nächst|naechst|kommend)\w*\s+wochenende\b", clean):
        return _weekend_window(today, 1, "nächstes Wochenende")
    if re.search(r"\b(?:letzt|vorig|vergangen)\w*\s+wochenende\b", clean):
        return _weekend_window(today, -1, "letztes Wochenende")
    if re.search(r"\b(?:dies|aktuell)\w*\s+wochenende\b", clean):
        return _weekend_window(today, 0, "dieses Wochenende")
    if re.search(r"\b(?:wochenende)\b", clean):
        return _weekend_window(today, 0, "dieses Wochenende")
    if re.search(r"\b(?:nächst|naechst|kommend)\w*\s+woche\b", clean):
        return _week_window(today, 1, "nächste Woche")
    if re.search(r"\b(?:letzt|vorig|vergangen)\w*\s+woche\b", clean):
        return _week_window(today, -1, "letzte Woche")
    if re.search(r"\b(?:dies|aktuell)\w*\s+woche\b", clean):
        return _week_window(today, 0, "diese Woche")
    if re.search(r"\b(?:nächst|naechst|kommend)\w*\s+monat\b", clean):
        return _shift_month(today, 1, "nächsten Monat")
    if re.search(r"\b(?:letzt|vorig|vergangen)\w*\s+monat\b", clean):
        return _shift_month(today, -1, "letzten Monat")
    if re.search(r"\b(?:dies|aktuell)\w*\s+monat\b", clean):
        return _shift_month(today, 0, "diesen Monat")
    month_match = re.search(
        r"\b(" + "|".join(_MONTHS) + r")\b(?:\s+(\d{4}))?", clean
    )
    if month_match:
        number = _MONTHS[month_match.group(1)]
        if month_match.group(2):
            year = int(month_match.group(2))
        else:
            year = today.year + (1 if number < today.month else 0)
        return _month_window(
            year, number, f"{_MONTH_NAMES[number]} {year}"
        )
    if re.search(r"\b(?:nächst|naechst|kommend)\w*\s+jahr\b", clean):
        value = today.year + 1
        return DateWindow(date(value, 1, 1), date(value, 12, 31), "nächstes Jahr")
    if re.search(r"\b(?:letzt|vorig|vergangen)\w*\s+jahr\b", clean):
        value = today.year - 1
        return DateWindow(date(value, 1, 1), date(value, 12, 31), "letztes Jahr")
    if re.search(r"\b(?:dies|aktuell)\w*\s+jahr\b", clean):
        return DateWindow(
            date(today.year, 1, 1),
            date(today.year, 12, 31),
            "dieses Jahr",
        )
    year_match = re.search(r"\b(?:im\s+)?jahr\s+(\d{4})\b", clean)
    if year_match is None:
        year_match = re.search(
            r"(?<![\d.])(20\d{2}|21\d{2})(?![\d.])", clean
        )
    if year_match:
        value = int(year_match.group(1))
        return DateWindow(
            date(value, 1, 1), date(value, 12, 31), str(value)
        )
    return None


_LIST_CUES = re.compile(
    r"\b(?:termine?|kalender|zeitplan|zeig\w*|liste\w*|"
    r"was\s+(?:steht|habe|ist|war)|"
    r"habe\s+ich\b.*\bzeit|"
    r"(?:bin|waere|wäre)\s+ich\b.*\b(?:frei|verplant))\b",
    re.IGNORECASE,
)


def is_list_query(text: str) -> bool:
    clean = (text or "").strip()
    return bool(clean and _LIST_CUES.search(clean))
