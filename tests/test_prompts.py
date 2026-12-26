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

    def test_summary_schema_limits_sources_and_refs(self):
        schema = prompts.summary_schema(3, ("T1", "T2"), compact=True)
        changes = schema["properties"]["aenderungen"]
        self.assertEqual(changes["maxItems"], 6)
        self.assertEqual(list(schema["properties"]), ["aenderungen"])
        self.assertEqual(schema["required"], ["aenderungen"])
        variants = changes["items"]["oneOf"]
        self.assertEqual(len(variants), 3)
        by_op = {
            item["properties"]["vorgang"]["enum"][0]: item for item in variants
        }
        neu = by_op["neu"]
        self.assertEqual(neu["properties"]["quelle"]["maximum"], 3)
        self.assertEqual(neu["required"], ["vorgang", "quelle", "titel", "datum"])
        self.assertNotIn("referenz", neu["properties"])
        move = by_op["verschieben"]
        self.assertEqual(
            move["properties"]["referenz"]["enum"], ["T1", "T2"]
        )
        self.assertIn("anyOf", move)
        empty = prompts.summary_schema(1, ())
        only = empty["properties"]["aenderungen"]["items"]["oneOf"]
        self.assertEqual(len(only), 1)
        self.assertEqual(only[0]["properties"]["vorgang"]["enum"], ["neu"])
        base = prompts.SUMMARY_SCHEMA["properties"]["aenderungen"]["items"][
            "oneOf"
        ]
        self.assertEqual(len(base), 3)
        date_pattern = base[0]["properties"]["datum"]["pattern"]
        self.assertRegex("2026-12-21", date_pattern)
        self.assertNotRegex("2426-12-24", date_pattern)
        self.assertRegex("1999-01-01", date_pattern)

    def test_prompts_resolve_dates_without_year_and_false_storage(self):
        self.assertIn("nächste zukünftige Vorkommen", prompts.CHAT_SYSTEM_PROMPT)
        self.assertIn("4. Januar", prompts.CHAT_SYSTEM_PROMPT)
        self.assertIn("Sage niemals", prompts.CHAT_SYSTEM_PROMPT)
        self.assertIn("niemals als String", prompts.SUMMARY_SYSTEM_PROMPT)
        self.assertIn("nächste zukünftige Vorkommen", prompts.SUMMARY_SYSTEM_PROMPT)
        self.assertIn("4. Januar", prompts.SUMMARY_SYSTEM_PROMPT)
        self.assertIn("Fragen, Smalltalk", prompts.SUMMARY_SYSTEM_PROMPT)
        self.assertIn("niemals in einem anderen Jahrhundert", prompts.SUMMARY_SYSTEM_PROMPT)
        self.assertIn("Titel ist der Anlass", prompts.SUMMARY_SYSTEM_PROMPT)
        self.assertIn("00:00 ist keine Standardzeit", prompts.SUMMARY_SYSTEM_PROMPT)
        self.assertIn("nicht erneut an", prompts.SUMMARY_SYSTEM_PROMPT)
        self.assertIn("Silvester", prompts.SUMMARY_SYSTEM_PROMPT)
        self.assertIn("Assistentenantworten sind keine Terminquelle", prompts.SUMMARY_SYSTEM_PROMPT)
        self.assertIn("ohne Markdown", prompts.CHAT_SYSTEM_PROMPT)
        self.assertIn("technischen Termin-IDs", prompts.CHAT_SYSTEM_PROMPT)
        self.assertIn("• ", prompts.CHAT_SYSTEM_PROMPT)
        self.assertIn("keine Erinnerungen", prompts.CHAT_SYSTEM_PROMPT)
        self.assertIn("Ganztägig", prompts.CHAT_SYSTEM_PROMPT)
        self.assertIn("schreibwunsch", prompts.CHAT_SYSTEM_PROMPT)
        self.assertIn("schreibwunsch", prompts.CHAT_SCHEMA["required"])


if __name__ == "__main__":
    unittest.main()
