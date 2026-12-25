import unittest
from datetime import date, datetime
from zoneinfo import ZoneInfo

from modules.dates import detect_window, is_list_query


class DateWindowTests(unittest.TestCase):
    def setUp(self):
        self.tz = ZoneInfo("Europe/Berlin")
        self.now = datetime(2026, 12, 25, 12, 0, tzinfo=self.tz)

    def test_this_week_is_monday_to_sunday(self):
        window = detect_window("Zeigst du mir die Termine für diese Woche?", self.now)
        self.assertEqual(window.start, date(2026, 12, 21))
        self.assertEqual(window.end, date(2026, 12, 27))
        self.assertTrue(window.contains(date(2026, 12, 22)))
        self.assertFalse(window.contains(date(2026, 12, 28)))

    def test_relative_week_and_month_windows(self):
        next_week = detect_window("Was steht nächste Woche an?", self.now)
        self.assertEqual(next_week.start, date(2026, 12, 28))
        self.assertEqual(next_week.end, date(2027, 1, 3))
        last_week = detect_window("Was war letzte Woche?", self.now)
        self.assertEqual(last_week.start, date(2026, 12, 14))
        self.assertEqual(last_week.end, date(2026, 12, 20))
        month = detect_window("Welche Termine habe ich diesen Monat?", self.now)
        self.assertEqual(month.start, date(2026, 12, 1))
        self.assertEqual(month.end, date(2026, 12, 31))
        january = detect_window("Was habe ich im Januar?", self.now)
        self.assertEqual(january.start, date(2027, 1, 1))
        january_explicit = detect_window("Termine im Januar 2026", self.now)
        self.assertEqual(january_explicit.start, date(2026, 1, 1))

    def test_relative_year_and_day_windows(self):
        year = detect_window("Was steht dieses Jahr an?", self.now)
        self.assertEqual(year.start, date(2026, 1, 1))
        self.assertEqual(year.end, date(2026, 12, 31))
        next_year = detect_window("Termine nächstes Jahr", self.now)
        self.assertEqual(next_year.start, date(2027, 1, 1))
        bare_year = detect_window("Termine 2027", self.now)
        self.assertEqual(bare_year.start, date(2027, 1, 1))
        self.assertEqual(bare_year.end, date(2027, 12, 31))
        yesterday = detect_window("Was war gestern?", self.now)
        self.assertEqual(yesterday.start, date(2026, 12, 24))
        self.assertEqual(yesterday.end, date(2026, 12, 24))
        weekend = detect_window("Was ist am Wochenende?", self.now)
        self.assertEqual(weekend.start, date(2026, 12, 26))
        self.assertEqual(weekend.end, date(2026, 12, 27))
        next_weekend = detect_window("Termine nächstes Wochenende", self.now)
        self.assertEqual(next_weekend.start, date(2027, 1, 2))
        self.assertEqual(next_weekend.end, date(2027, 1, 3))

    def test_greeting_morgen_is_not_tomorrow(self):
        self.assertIsNone(detect_window("Guten Morgen!", self.now))
        self.assertIsNone(detect_window("Guten Morgen, wie geht es dir?", self.now))
        self.assertIsNotNone(detect_window("Morgen um zehn", self.now))

    def test_list_query_detection(self):
        self.assertTrue(
            is_list_query("Zeigst du mir mal die Termine für diese Woche?")
        )
        self.assertTrue(is_list_query("Was steht nächste Woche an?"))
        self.assertTrue(is_list_query("Habe ich diesen Monat Zeit?"))
        self.assertFalse(is_list_query("Und morgen?"))
        self.assertFalse(is_list_query("Nächste Woche habe ich Geburtstag"))


if __name__ == "__main__":
    unittest.main()
