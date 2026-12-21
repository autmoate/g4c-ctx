import unittest
from datetime import datetime
from zoneinfo import ZoneInfo

from modules.prompts import format_time_anchor, format_user_turn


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


if __name__ == "__main__":
    unittest.main()
