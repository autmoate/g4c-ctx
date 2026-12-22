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
