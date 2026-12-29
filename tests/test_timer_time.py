import unittest
from datetime import date, datetime, time, timezone
from zoneinfo import ZoneInfo

from modules.timer_time import (
    TimerTimeError,
    absolute_due,
    format_label,
    relative_due,
    resolve_local,
)

TZ = ZoneInfo("Europe/Berlin")
NOW = datetime(2026, 12, 28, 14, 30, tzinfo=TZ)


class TimerTimeTests(unittest.TestCase):
    def test_relative_due_uses_elapsed_time(self):
        due = relative_due(90, NOW)
        self.assertEqual(
            due,
            datetime(2026, 12, 28, 15, 0, tzinfo=timezone.utc),
        )

    def test_absolute_due_is_stored_in_utc(self):
        due = absolute_due(date(2027, 1, 3), time(9, 30), TZ, NOW)
        self.assertEqual(due.isoformat(), "2027-01-03T08:30:00+00:00")

    def test_past_and_invalid_relative_are_rejected(self):
        with self.assertRaises(TimerTimeError):
            absolute_due(date(2026, 12, 28), time(9, 0), TZ, NOW)
        with self.assertRaises(TimerTimeError):
            relative_due(0, NOW)

    def test_dst_gap_is_rejected(self):
        with self.assertRaises(TimerTimeError):
            resolve_local(date(2026, 3, 29), time(2, 30), TZ)

    def test_dst_ambiguous_time_is_rejected(self):
        with self.assertRaises(TimerTimeError):
            resolve_local(date(2026, 10, 25), time(2, 30), TZ)

    def test_year_boundary_and_labels(self):
        due = absolute_due(date(2027, 1, 1), time(0, 15), TZ, NOW)
        self.assertEqual(format_label(due, TZ, NOW), "01.01.2027, 00:15 Uhr")
        due = absolute_due(date(2026, 12, 29), time(9, 0), TZ, NOW)
        self.assertEqual(format_label(due, TZ, NOW), "morgen, 09:00 Uhr")


if __name__ == "__main__":
    unittest.main()
