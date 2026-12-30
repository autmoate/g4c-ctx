import unittest
from datetime import datetime
from zoneinfo import ZoneInfo

from modules.time_resolver import resolve

ZONE = ZoneInfo("Europe/Berlin")
BASE = datetime(2026, 12, 28, 14, 17, tzinfo=ZONE)


def time_item(body, value, grain="minute"):
    return {"body": body, "value": {"type": "value", "grain": grain, "value": value}}


def duration_item(body, seconds):
    return {"body": body, "value": {"normalized": {"unit": "second", "value": seconds}}}


class ResolverTests(unittest.TestCase):
    def test_relative_duration_is_not_added_twice(self):
        result = resolve(
            [time_item("in 15 Minuten", "2026-12-28T14:32:00+01:00", "second")],
            [duration_item("15 Minuten", 900)],
            BASE,
            ZONE,
        )
        self.assertEqual(result.status, "resolved")
        self.assertEqual(result.due_utc.isoformat(), "2026-12-28T13:32:00+00:00")

    def test_duration_only_uses_message_time(self):
        result = resolve([], [duration_item("15 Minuten", 900)], BASE, ZONE)
        self.assertEqual(result.status, "resolved")
        self.assertEqual(result.due_utc.isoformat(), "2026-12-28T13:32:00+00:00")

    def test_bare_duration_without_anchor_is_ambiguous(self):
        result = resolve(
            [time_item("eine halbe Stunde", "2026-12-28T14:47:00+01:00", "second")],
            [duration_item("eine halbe Stunde", 1800)],
            BASE,
            ZONE,
        )
        self.assertEqual(result.status, "ambiguous")

    def test_day_without_clock_is_incomplete(self):
        result = resolve([time_item("morgen", "2026-12-29T00:00:00+01:00", "day")], [], BASE, ZONE)
        self.assertEqual(result.status, "incomplete")

    def test_multiple_times_are_ambiguous(self):
        result = resolve(
            [
                time_item("morgen um 9", "2026-12-29T09:00:00+01:00", "hour"),
                time_item("übermorgen um 17", "2026-12-30T17:00:00+01:00", "hour"),
            ],
            [],
            BASE,
            ZONE,
        )
        self.assertEqual(result.status, "ambiguous")

    def test_day_and_plain_clock_are_combined(self):
        result = resolve(
            [
                time_item("morgen", "2026-12-29T00:00:00+01:00", "day"),
                time_item("um zehn", "2026-12-29T10:00:00+01:00", "hour"),
            ],
            [],
            BASE,
            ZONE,
        )
        self.assertEqual(result.status, "resolved")
        self.assertEqual(result.local.strftime("%Y-%m-%d %H:%M"), "2026-12-29 10:00")

    def test_clock_fragment_with_extra_date_is_ambiguous(self):
        day = time_item("Am dritten", "2027-01-03T00:00:00+01:00", "day")
        day["value"]["values"] = [
            {"type": "value", "value": "2027-01-03T00:00:00.000+01:00"},
            {"type": "value", "value": "2027-02-03T00:00:00.000+01:00"},
        ]
        clock = time_item("Ersten um zehn", "2027-01-01T10:00:00+01:00", "hour")
        clock["value"]["values"] = [
            {"type": "value", "value": "2027-01-01T10:00:00.000+01:00"},
            {"type": "value", "value": "2027-02-01T10:00:00.000+01:00"},
        ]
        result = resolve([day, clock], [], BASE, ZONE)
        self.assertEqual(result.status, "ambiguous")

    def test_dst_gap_is_invalid(self):
        result = resolve([time_item("02:30", "2027-03-28T02:30:00+02:00")], [], BASE, ZONE)
        self.assertEqual(result.status, "invalid")

    def test_dst_ambiguous_is_ambiguous(self):
        result = resolve([time_item("02:30", "2027-10-31T02:30:00+01:00")], [], BASE, ZONE)
        self.assertEqual(result.status, "ambiguous")

    def test_year_change_is_resolved(self):
        result = resolve(
            [time_item("1. Januar", "2027-01-01T10:00:00+01:00", "hour")],
            [],
            BASE,
            ZONE,
        )
        self.assertEqual(result.status, "resolved")
        self.assertEqual(result.local.strftime("%Y-%m-%d %H:%M"), "2027-01-01 10:00")

    def test_no_time_is_missing(self):
        self.assertEqual(resolve([], [], BASE, ZONE).status, "missing")

    def test_malformed_payload_does_not_crash(self):
        result = resolve([{"body": "x", "value": {"type": "value"}}], [{"value": None}], BASE, ZONE)
        self.assertEqual(result.status, "missing")


if __name__ == "__main__":
    unittest.main()
