import unittest

from modules.stt import normalize_transcript


class TranscriptNormalizationTests(unittest.TestCase):
    def test_ordinal_day_and_month_to_numeric_date(self):
        self.assertEqual(
            normalize_transcript(
                "Trage für den einunddreißigsten zwölften Silvester ein."
            ),
            "Trage für den 31.12. Silvester ein.",
        )
        self.assertEqual(
            normalize_transcript("Einunddreißigster Zwölfter Silvester"),
            "31.12. Silvester",
        )
        self.assertEqual(
            normalize_transcript("Am dreißigsten Dezember ist der Termin."),
            "Am 30.12. ist der Termin.",
        )

    def test_ordinal_day_with_month_name(self):
        self.assertEqual(
            normalize_transcript("Für den ersten Januar bitte Neujahr."),
            "Für den 1.1. bitte Neujahr.",
        )
        self.assertEqual(
            normalize_transcript("Am einunddreissigsten Jänner"),
            "Am 31.1.",
        )

    def test_numeric_dates_and_non_dates_stay_unchanged(self):
        self.assertEqual(
            normalize_transcript("Am 31.12.2026 ist Silvester."),
            "Am 31.12.2026 ist Silvester.",
        )
        self.assertEqual(
            normalize_transcript("Der erste Termin ist wichtig."),
            "Der erste Termin ist wichtig.",
        )


if __name__ == "__main__":
    unittest.main()
