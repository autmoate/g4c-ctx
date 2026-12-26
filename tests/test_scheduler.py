import unittest
from datetime import datetime
from zoneinfo import ZoneInfo

from modules.scheduler import next_summary_at


class SchedulerTests(unittest.TestCase):
    def setUp(self):
        self.tz = ZoneInfo("Europe/Berlin")

    def test_before_midnight_targets_same_day(self):
        now = datetime(2026, 12, 20, 23, 58, tzinfo=self.tz)
        self.assertEqual(
            next_summary_at(now),
            datetime(2026, 12, 21, 0, 5, tzinfo=self.tz),
        )

    def test_after_target_rolls_to_next_day(self):
        now = datetime(2026, 12, 21, 0, 5, tzinfo=self.tz)
        self.assertEqual(
            next_summary_at(now),
            datetime(2026, 12, 22, 0, 5, tzinfo=self.tz),
        )

    def test_transition_days_keep_local_wall_clock(self):
        spring = datetime(2026, 3, 28, 23, 58, tzinfo=self.tz)
        self.assertEqual(
            next_summary_at(spring),
            datetime(2026, 3, 29, 0, 5, tzinfo=self.tz),
        )
        autumn = datetime(2026, 10, 24, 23, 58, tzinfo=self.tz)
        self.assertEqual(
            next_summary_at(autumn),
            datetime(2026, 10, 25, 0, 5, tzinfo=self.tz),
        )


if __name__ == "__main__":
    unittest.main()
