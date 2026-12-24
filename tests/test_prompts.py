import unittest
from datetime import datetime
from zoneinfo import ZoneInfo

from modules import prompts
from modules.prompts import (
    format_day_month_hints,
    format_time_anchor,
    format_user_turn,
)


class PromptTests(unittest.TestCase):
    def setUp(self):
        self.tz = ZoneInfo("Europe/Berlin")

    def test_anchor_keeps_original_message_time(self):
        when = datetime(2026, 12, 20, 23, 58, tzinfo=self.tz)
        text = format_time_anchor(when)
        self.assertIn("Sonntag, 20.12.2026, 23:58 Uhr", text)
        self.assertIn("UTC+01:00", text)

    def test_after_midnight_stays_on_original_turn(self):
        before = datetime(2026, 12, 20, 23, 58, tzinfo=self.tz)
        after = datetime(2026, 12, 21, 0, 2, tzinfo=self.tz)
        self.assertIn("20.12.2026", format_user_turn("morgen", before))
        self.assertIn("21.12.2026", format_user_turn("morgen", after))

    def test_naive_time_is_rejected(self):
        with self.assertRaises(ValueError):
            format_time_anchor(datetime(2026, 12, 20, 23, 58))

    def test_day_month_hints_use_next_future_year(self):
        when = datetime(2026, 12, 24, 12, 0, tzinfo=self.tz)
        text = "4.1. um 9 Uhr und 5.1. um 12 Uhr"
        self.assertEqual(
            format_day_month_hints(text, when),
            "Datumsbezug: 4.1.=2027-01-04, 5.1.=2027-01-05",
        )

    def test_prompts_resolve_dates_without_year_and_false_storage(self):
        self.assertIn("nächste zukünftige Vorkommen", prompts.CHAT_SYSTEM_PROMPT)
        self.assertIn("4. Januar", prompts.CHAT_SYSTEM_PROMPT)
        self.assertIn("Sage niemals", prompts.CHAT_SYSTEM_PROMPT)
        self.assertIn("niemals als String", prompts.SUMMARY_SYSTEM_PROMPT)
        self.assertIn("nächste zukünftige Vorkommen", prompts.SUMMARY_SYSTEM_PROMPT)
        self.assertIn("4. Januar", prompts.SUMMARY_SYSTEM_PROMPT)


if __name__ == "__main__":
    unittest.main()
