import unittest
from datetime import date, datetime
from zoneinfo import ZoneInfo

from modules.dates import window_for


class DateWindowTests(unittest.TestCase):
    def setUp(self):
        self.tz = ZoneInfo("Europe/Berlin")
        self.now = datetime(2026, 12, 25, 12, 0, tzinfo=self.tz)

    def test_this_week_is_monday_to_sunday(self):
        window = window_for("diese_woche", self.now)
        self.assertEqual(window.start, date(2026, 12, 21))
        self.assertEqual(window.end, date(2026, 12, 27))
        self.assertTrue(window.contains(date(2026, 12, 22)))
        self.assertFalse(window.contains(date(2026, 12, 28)))

    def test_relative_week_and_month_windows(self):
        next_week = window_for("naechste_woche", self.now)
        self.assertEqual(next_week.start, date(2026, 12, 28))
        self.assertEqual(next_week.end, date(2027, 1, 3))
        last_week = window_for("letzte_woche", self.now)
        self.assertEqual(last_week.start, date(2026, 12, 14))
        self.assertEqual(last_week.end, date(2026, 12, 20))
        month = window_for("diesen_monat", self.now)
        self.assertEqual(month.start, date(2026, 12, 1))
        self.assertEqual(month.end, date(2026, 12, 31))

    def test_relative_year_and_day_windows(self):
        year = window_for("dieses_jahr", self.now)
        self.assertEqual(year.start, date(2026, 1, 1))
        self.assertEqual(year.end, date(2026, 12, 31))
        next_year = window_for("naechstes_jahr", self.now)
        self.assertEqual(next_year.start, date(2027, 1, 1))
        yesterday = window_for("gestern", self.now)
        self.assertEqual(yesterday.start, date(2026, 12, 24))
        self.assertEqual(yesterday.end, date(2026, 12, 24))
        weekend = window_for("wochenende", self.now)
        self.assertEqual(weekend.start, date(2026, 12, 26))
        self.assertEqual(weekend.end, date(2026, 12, 27))

    def test_unknown_period_is_rejected(self):
        with self.assertRaises(ValueError):
            window_for("irgendwann", self.now)


if __name__ == "__main__":
    unittest.main()
