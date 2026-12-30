import unittest
from datetime import datetime
from zoneinfo import ZoneInfo

from modules.diagnostics import DebugInfo, debug_text, with_test_notice
from modules.duckling import TimeAnalysis
from modules.time_resolver import TimeResult

ZONE = ZoneInfo("Europe/Berlin")


def resolved():
    return TimeResult(
        "resolved",
        local=datetime(2026, 12, 28, 14, 32, tzinfo=ZONE),
        reason="Dauer ab Nachrichtenzeit",
    )


class DiagnosticsTests(unittest.TestCase):
    def test_test_notice_is_appended(self):
        value = with_test_notice("Antwort")
        self.assertTrue(value.startswith("Antwort"))
        self.assertIn("keine Speicherung oder Zustellung", value)

    def test_debug_contains_time_and_latencies_without_classification(self):
        text = debug_text(
            DebugInfo(
                time=TimeAnalysis(resolved(), 0.007),
                gemma_seconds=2.61,
                stt_seconds=1.02,
                transcript="Erinnere mich morgen.",
            )
        )
        self.assertIn("Zeit: resolved", text)
        self.assertIn("Ziel: 28.12.2026 14:32", text)
        self.assertIn("Gemma: 2,61 s", text)
        self.assertIn("Duckling: 7 ms", text)
        self.assertIn("STT: 1,02 s", text)
        self.assertIn("Transkript", text)
        self.assertNotIn("Entailment", text)
        self.assertNotIn("Neutral", text)
        self.assertNotIn("Contradiction", text)

    def test_debug_error_has_no_invented_time(self):
        text = debug_text(DebugInfo(time=None, gemma_seconds=2.0))
        self.assertIn("Zeit: Fehler", text)
        self.assertIn("Ziel: -", text)


if __name__ == "__main__":
    unittest.main()
