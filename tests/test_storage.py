import tempfile
import unittest
from datetime import date, datetime, time
from pathlib import Path
from zoneinfo import ZoneInfo

from modules.storage import StateError, StateStore
from modules.summary import Appointment, SummaryState


class StorageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.store = StateStore(self.root)
        self.when = datetime(2026, 12, 21, 0, 5, tzinfo=ZoneInfo("Europe/Berlin"))
        self.state = SummaryState(
            note="Werkstatt steht.",
            open_points=("Rückfrage offen",),
            appointments=(
                Appointment("T1", "Werkstatt", date(2026, 12, 21), time(11, 30), 1, "Alice"),
                Appointment("T2", "Chorprobe", date(2026, 12, 22), None, 1, "Bob"),
            ),
            next_ref=3,
            version=2,
        )

    def tearDown(self):
        self.tmp.cleanup()

    def test_markdown_roundtrip_and_id_in_title(self):
        self.store.save(
            "user", 123, self.state, title="Kalender von Alice", when=self.when
        )
        path = self.root / "summaries" / "summary_user_123.md"
        text = path.read_text(encoding="utf-8")
        self.assertIn("# Kalender von Alice (123)", text)
        self.assertIn("Werkstatt", text)
        loaded = self.store.load("user", 123)
        self.assertEqual(loaded.note, "Werkstatt steht.")
        self.assertEqual(len(loaded.appointments), 2)
        self.assertEqual(loaded.appointments[0].owner, "Alice")
        self.assertIsNone(loaded.appointments[1].time)
        self.assertEqual(loaded.next_ref, 3)
        self.assertEqual(loaded.version, 2)
        self.assertIn("<!-- g4c-next-ref: 3 -->", text)
        self.assertIn("<!-- g4c-state-version: 2 -->", text)

    def test_next_ref_and_version_persist_when_highest_event_is_removed(self):
        self.store.save(
            "user", 123, self.state, title="Kalender", when=self.when
        )
        pruned = SummaryState(
            note="Only one left.",
            appointments=(self.state.appointments[0],),
            next_ref=3,
            version=3,
        )
        self.store.save("user", 123, pruned, title="Kalender", when=self.when)
        loaded = self.store.load("user", 123)
        self.assertEqual(loaded.next_ref, 3)
        self.assertEqual(loaded.version, 3)
        self.assertEqual([item.ref for item in loaded.appointments], ["T1"])


    def test_text_fields_are_flattened_and_sections_stay_valid(self):
        state = SummaryState(
            note="## Termine\n- T9 | 2026-12-21",
            open_points=("a\nb",),
            appointments=(
                Appointment(
                    "T1",
                    "Werkstatt\nAuto",
                    date(2026, 12, 21),
                    time(10, 0),
                    1,
                    "Alice\nBob",
                ),
            ),
            next_ref=2,
            version=1,
        )
        self.store.save(
            "user", 123, state, title="Kalender\nTest", when=self.when
        )
        loaded = self.store.load("user", 123)
        self.assertEqual(loaded.note, "Termine - T9 | 2026-12-21")
        self.assertEqual(loaded.open_points, ("a b",))
        self.assertEqual(loaded.appointments[0].title, "Werkstatt Auto")
        self.assertEqual(loaded.appointments[0].owner, "Alice Bob")
        text = (self.root / "summaries" / "summary_user_123.md").read_text(
            encoding="utf-8"
        )
        self.assertIn("# Kalender Test (123)", text)

    def test_duplicate_section_fails_closed(self):
        main = self.root / "summaries" / "summary_user_321.md"
        main.parent.mkdir(parents=True, exist_ok=True)
        main.write_text(
            "# Kalender (321)\n"
            "<!-- g4c-version: 1 -->\n"
            "## Notiz\n\n"
            "## Offen\n\n"
            "## Termine\n"
            "## Termine\n",
            encoding="utf-8",
        )
        with self.assertRaises(StateError):
            self.store.load("user", 321)


    def test_corrupt_primary_does_not_overwrite_good_backup(self):
        self.store.save(
            "user", 123, self.state, title="Kalender", when=self.when
        )
        second = SummaryState(
            note="Zweiter Stand", appointments=(), next_ref=1, version=3
        )
        self.store.save(
            "user", 123, second, title="Kalender", when=self.when
        )
        main = self.root / "summaries" / "summary_user_123.md"
        backup = main.with_name(main.name + ".bak")
        main.write_text("kaputt", encoding="utf-8")
        third = SummaryState(
            note="Dritter Stand", appointments=(), next_ref=1, version=4
        )
        self.store.save(
            "user", 123, third, title="Kalender", when=self.when
        )
        self.assertIn("Werkstatt", backup.read_text(encoding="utf-8"))
        self.assertIn("Dritter Stand", main.read_text(encoding="utf-8"))

    def test_legacy_file_without_state_comments_still_loads(self):
        path = self.root / "summaries" / "summary_user_5.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            "# Kalender (5)\n"
            "<!-- g4c-version: 1 -->\n"
            "Stand: 2026-12-21 00:05\n\n"
            "## Notiz\n\n"
            "## Offen\n\n"
            "## Termine\n"
            "- T4 | 2026-12-21 | 10:00 | Werkstatt | Alice\n",
            encoding="utf-8",
        )
        loaded = self.store.load("user", 5)
        self.assertEqual(loaded.next_ref, 5)
        self.assertEqual(loaded.version, 0)
        self.assertEqual(loaded.appointments[0].ref, "T4")

    def test_group_file_uses_group_id(self):
        self.store.save(
            "group", -1001, self.state, title="Gruppenkalender", when=self.when
        )
        path = self.root / "summaries" / "summary_group_-1001.md"
        self.assertTrue(path.exists())
        self.assertIn("# Gruppenkalender (-1001)", path.read_text(encoding="utf-8"))

    def test_second_save_creates_backup_and_recovers(self):
        self.store.save(
            "user", 123, self.state, title="Kalender", when=self.when
        )
        changed = SummaryState(note="Neu", appointments=(), next_ref=1, version=3)
        self.store.save(
            "user", 123, changed, title="Kalender", when=self.when
        )
        main = self.root / "summaries" / "summary_user_123.md"
        backup = main.with_name(main.name + ".bak")
        self.assertTrue(backup.exists())
        self.assertIn("Werkstatt", backup.read_text(encoding="utf-8"))
        main.write_text("kaputt", encoding="utf-8")
        recovered = self.store.load("user", 123)
        self.assertIn("Werkstatt", recovered.note + recovered.appointments[0].title)

    def test_broken_primary_and_backup_fail_closed(self):
        main = self.root / "summaries" / "summary_user_123.md"
        main.parent.mkdir(parents=True, exist_ok=True)
        main.write_text("kaputt", encoding="utf-8")
        with self.assertRaises(StateError):
            self.store.load("user", 123)

    def test_delete_removes_primary_and_backup(self):
        self.store.save("user", 123, self.state, title="Kalender", when=self.when)
        self.store.save("user", 123, self.state, title="Kalender", when=self.when)
        self.store.delete("user", 123)
        self.assertFalse((self.root / "summaries" / "summary_user_123.md").exists())
        self.assertFalse(
            (self.root / "summaries" / "summary_user_123.md.bak").exists()
        )


if __name__ == "__main__":
    unittest.main()
