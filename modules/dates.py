"""Deterministic date windows selected by the model."""
from __future__ import annotations

import calendar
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


PERIODS = (
    "heute",
    "gestern",
    "morgen",
    "vorgestern",
    "uebermorgen",
    "wochenende",
    "diese_woche",
    "naechste_woche",
    "letzte_woche",
    "diesen_monat",
    "naechsten_monat",
    "letzten_monat",
    "dieses_jahr",
    "naechstes_jahr",
    "letztes_jahr",
)


def _month_window(year: int, month: int, label: str) -> DateWindow:
    last = calendar.monthrange(year, month)[1]
    return DateWindow(date(year, month, 1), date(year, month, last), label)


def _week_window(day: date, offset: int, label: str) -> DateWindow:
    monday = day - timedelta(days=day.weekday()) + timedelta(weeks=offset)
    return DateWindow(monday, monday + timedelta(days=6), label)


def _weekend_window(day: date, offset: int, label: str) -> DateWindow:
    monday = day - timedelta(days=day.weekday()) + timedelta(weeks=offset)
    return DateWindow(
        monday + timedelta(days=5), monday + timedelta(days=6), label
    )


def _shift_month(day: date, offset: int, label: str) -> DateWindow:
    index = day.year * 12 + day.month - 1 + offset
    return _month_window(index // 12, index % 12 + 1, label)


def window_for(period: str, now: datetime) -> DateWindow:
    if now.tzinfo is None:
        raise ValueError("Zeitfenster benötigen eine Zeitzone.")
    today = now.date()
    if period == "heute":
        return DateWindow(today, today, "heute")
    if period == "gestern":
        day = today - timedelta(days=1)
        return DateWindow(day, day, "gestern")
    if period == "morgen":
        day = today + timedelta(days=1)
        return DateWindow(day, day, "morgen")
    if period == "vorgestern":
        day = today - timedelta(days=2)
        return DateWindow(day, day, "vorgestern")
    if period == "uebermorgen":
        day = today + timedelta(days=2)
        return DateWindow(day, day, "übermorgen")
    if period == "wochenende":
        return _weekend_window(today, 0, "dieses Wochenende")
    if period == "diese_woche":
        return _week_window(today, 0, "diese Woche")
    if period == "naechste_woche":
        return _week_window(today, 1, "nächste Woche")
    if period == "letzte_woche":
        return _week_window(today, -1, "letzte Woche")
    if period == "diesen_monat":
        return _shift_month(today, 0, "diesen Monat")
    if period == "naechsten_monat":
        return _shift_month(today, 1, "nächsten Monat")
    if period == "letzten_monat":
        return _shift_month(today, -1, "letzten Monat")
    if period == "dieses_jahr":
        return DateWindow(
            date(today.year, 1, 1), date(today.year, 12, 31), "dieses Jahr"
        )
    if period == "naechstes_jahr":
        value = today.year + 1
        return DateWindow(date(value, 1, 1), date(value, 12, 31), "nächstes Jahr")
    if period == "letztes_jahr":
        value = today.year - 1
        return DateWindow(date(value, 1, 1), date(value, 12, 31), "letztes Jahr")
    raise ValueError("Unbekannter Zeitraum.")
