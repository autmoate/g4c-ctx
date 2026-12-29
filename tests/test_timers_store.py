import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from modules.timers_store import TimerDraft, TimerStore

ROOT = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 12, 28, 14, 30, tzinfo=timezone.utc)


class TimerStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "timers.sqlite3"
        self.store = TimerStore(self.path)

    def tearDown(self):
        self.tmp.cleanup()

    def draft(self, text="Werkstatt", chat_id=1, creator_id=1, due=None):
        return TimerDraft(chat_id, creator_id, text, due or NOW)

    def test_insert_open_and_scope_isolation(self):
        first = self.store.insert(self.draft("Eins", chat_id=1, creator_id=1))
        self.store.insert(self.draft("Zwei", chat_id=2, creator_id=1))
        self.assertEqual(first.id, 1)
        self.assertEqual(
            [item.text for item in self.store.open_for_chat(1)],
            ["Eins"],
        )
        self.assertEqual(
            [item.text for item in self.store.open_for_chat(2)],
            ["Zwei"],
        )
        self.assertIsNone(self.store.get_open(1, 2))
        self.assertEqual(self.path.parent.stat().st_mode & 0o777, 0o700)
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)

    def test_due_and_mark_sent_are_idempotent(self):
        item = self.store.insert(self.draft(due=NOW - timedelta(minutes=1)))
        self.assertEqual([row.id for row in self.store.due(NOW)], [item.id])
        self.assertTrue(
            self.store.mark_sent(
                1,
                item.id,
                item.due_at,
                item.text,
                NOW + timedelta(minutes=1),
            )
        )
        self.assertFalse(
            self.store.mark_sent(
                1,
                item.id,
                item.due_at,
                item.text,
                NOW + timedelta(minutes=2),
            )
        )
        self.assertEqual(self.store.due(NOW + timedelta(minutes=10)), [])

    def test_update_and_delete_require_unchanged_snapshot(self):
        item = self.store.insert(self.draft("Alt", due=NOW + timedelta(hours=1)))
        changed = self.store.update_if_unchanged(
            1,
            item.id,
            item.text,
            item.due_at,
            "Neu",
            item.due_at + timedelta(hours=1),
        )
        self.assertIsNotNone(changed)
        self.assertIsNone(
            self.store.update_if_unchanged(
                1,
                item.id,
                "Alt",
                item.due_at,
                "Falsch",
                item.due_at,
            )
        )
        self.assertIsNone(
            self.store.delete_if_unchanged(1, item.id, "Alt", item.due_at)
        )
        self.assertIsNotNone(
            self.store.delete_if_unchanged(
                1,
                item.id,
                "Neu",
                item.due_at + timedelta(hours=1),
            )
        )
        self.assertEqual(self.store.open_for_chat(1), [])

    def test_persistence_after_real_process_restart(self):
        code_insert = (
            "from datetime import datetime, timezone\n"
            "from modules.timers_store import TimerStore, TimerDraft\n"
            "import sys\n"
            "s=TimerStore(sys.argv[1])\n"
            "e=s.insert(TimerDraft(1, 1, 'Restart', datetime(2027,1,2,9,0,tzinfo=timezone.utc)))\n"
            "print(e.id)\n"
        )
        code_read = (
            "from modules.timers_store import TimerStore\n"
            "import sys\n"
            "s=TimerStore(sys.argv[1])\n"
            "print([(e.id, e.text) for e in s.open_for_chat(1)])\n"
        )
        env = {**os.environ, "PYTHONPATH": str(ROOT)}
        first = subprocess.run(
            [sys.executable, "-c", code_insert, str(self.path)],
            cwd=ROOT,
            env=env,
            check=True,
            capture_output=True,
            text=True,
        )
        second = subprocess.run(
            [sys.executable, "-c", code_read, str(self.path)],
            cwd=ROOT,
            env=env,
            check=True,
            capture_output=True,
            text=True,
        )
        self.assertEqual(first.stdout.strip(), "1")
        self.assertEqual(second.stdout.strip(), "[(1, 'Restart')]")


if __name__ == "__main__":
    unittest.main()
