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

    def test_combined_absolute_and_duration_prefers_utc_duration(self):
        reference = datetime(2026, 12, 28, 14, 17, 43, tzinfo=ZONE)
        result = resolve(
            [time_item("in zwei Stunden", "2026-12-28T16:17:00+01:00")],
            [duration_item("zwei Stunden", 7200)],
            reference,
            ZONE,
        )
        self.assertEqual(result.status, "resolved")
        self.assertEqual(result.local.strftime("%H:%M:%S"), "16:17:43")
        self.assertEqual(result.due_utc.isoformat(), "2026-12-28T15:17:43+00:00")

    def test_six_duration_references_are_second_accurate(self):
        cases = [
            (
                datetime(2026, 12, 28, 14, 17, 43, tzinfo=ZONE),
                "in 15 Minuten",
                "2026-12-28T14:32:00+01:00",
                "15 Minuten",
                900,
                "2026-12-28T13:32:43+00:00",
            ),
            (
                datetime(2026, 12, 28, 14, 17, 43, tzinfo=ZONE),
                "in zwei Stunden",
                "2026-12-28T16:17:00+01:00",
                "zwei Stunden",
                7200,
                "2026-12-28T15:17:43+00:00",
            ),
            (
                datetime(2026, 12, 31, 23, 55, 21, tzinfo=ZONE),
                "in zehn Minuten",
                "2027-01-01T00:05:00+01:00",
                "zehn Minuten",
                600,
                "2026-12-31T23:05:21+00:00",
            ),
            (
                datetime(2027, 3, 28, 1, 50, 0, tzinfo=ZONE),
                "in 20 Minuten",
                "2027-03-28T03:10:00+02:00",
                "20 Minuten",
                1200,
                "2027-03-28T01:10:00+00:00",
            ),
            (
                datetime(2027, 10, 31, 2, 50, 0, tzinfo=ZONE),
                "in 20 Minuten",
                "2027-10-31T03:10:00+01:00",
                "20 Minuten",
                1200,
                "2027-10-31T01:10:00+00:00",
            ),
            (
                datetime(2027, 5, 10, 9, 30, 0, tzinfo=ZONE),
                "in zwei Stunden",
                "2027-05-10T11:30:00+02:00",
                "zwei Stunden",
                7200,
                "2027-05-10T09:30:00+00:00",
            ),
        ]
        for reference, time_body, absolute, duration_body, seconds, expected in cases:
            with self.subTest(reference=reference.isoformat()):
                result = resolve(
                    [time_item(time_body, absolute)],
                    [duration_item(duration_body, seconds)],
                    reference,
                    ZONE,
                )
                self.assertEqual(result.status, "resolved")
                self.assertEqual(result.due_utc.isoformat(), expected)

    def test_duration_not_embedded_in_time_does_not_override_absolute_time(self):
        result = resolve(
            [time_item("morgen um 10 Uhr", "2026-12-29T10:00:00+01:00", "hour")],
            [duration_item("2 Stunden", 7200)],
            BASE,
            ZONE,
        )
        self.assertEqual(result.status, "resolved")
        self.assertEqual(result.local.strftime("%Y-%m-%d %H:%M"), "2026-12-29 10:00")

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

    def test_interval_start_is_a_time_fragment(self):
        raw = {
            "body": "ab 20 Uhr",
            "value": {
                "type": "interval",
                "from": {
                    "grain": "hour",
                    "value": "2026-12-31T20:00:00.000+01:00",
                },
            },
        }
        result = resolve([raw], [], BASE, ZONE)
        self.assertEqual(result.status, "resolved")
        self.assertEqual(result.local.strftime("%Y-%m-%d %H:%M"), "2026-12-31 20:00")

    def test_interval_day_range_does_not_become_duration_deadline(self):
        raw = {
            "body": "nächsten fünf Tage",
            "value": {
                "type": "interval",
                "from": {
                    "grain": "day",
                    "value": "2027-01-01T00:00:00.000+01:00",
                },
                "to": {
                    "grain": "day",
                    "value": "2027-01-06T00:00:00.000+01:00",
                },
            },
        }
        result = resolve(
            [raw],
            [duration_item("fünf Tage", 432000)],
            BASE,
            ZONE,
        )
        self.assertEqual(result.status, "incomplete")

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
