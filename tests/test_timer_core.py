import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from modules.timer_core import (
    TimerCore,
    TimerDraftError,
    TimerPermissionError,
)
from modules.timer_time import TimerTimeError
from modules.timers_store import TimerStore

TZ = ZoneInfo("Europe/Berlin")
NOW = datetime(2026, 12, 28, 14, 30, tzinfo=timezone.utc)


class TimerCoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = TimerStore(Path(self.tmp.name) / "timers.sqlite3")

    def tearDown(self):
        self.tmp.cleanup()

    def core(self):
        return TimerCore(
            self.store,
            TZ,
            allowed_user_ids={1},
            allowed_group_ids={-1001},
            clock=lambda: NOW,
        )

    def test_proposal_does_not_write_and_confirm_persists(self):
        core = self.core()
        draft = core.propose(chat_id=1, creator_id=1, text="Kaffee")
        self.assertFalse(draft.has_time)
        self.assertEqual(self.store.open_for_chat(1), [])
        updated = core.select_relative(
            draft.id, chat_id=1, creator_id=1, minutes=15
        )
        self.assertTrue(updated.has_time)
        timer = core.confirm(draft.id, chat_id=1, creator_id=1)
        self.assertEqual(timer.text, "Kaffee")
        self.assertEqual(timer.due_at, NOW + timedelta(minutes=15))
        self.assertEqual(len(self.store.open_for_chat(1)), 1)

    def test_open_draft_requires_manual_time(self):
        core = self.core()
        draft = core.propose(chat_id=1, creator_id=1, text="Irgendwann")
        self.assertFalse(draft.has_time)
        with self.assertRaises(TimerDraftError):
            core.confirm(draft.id, chat_id=1, creator_id=1)
        updated = core.select_relative(
            draft.id, chat_id=1, creator_id=1, minutes=30
        )
        self.assertTrue(updated.has_time)
        timer = core.confirm(draft.id, chat_id=1, creator_id=1)
        self.assertEqual(timer.due_at, NOW + timedelta(minutes=30))

    def test_manual_text_and_cancel_are_creator_bound(self):
        core = self.core()
        draft = core.propose(chat_id=1, creator_id=1, text="Arzt")
        with self.assertRaises(TimerDraftError):
            core.select_text(
                draft.id,
                chat_id=1,
                creator_id=2,
                date_text="29.12.2026",
                time_text="09:00",
            )
        selected = core.select_text(
            draft.id,
            chat_id=1,
            creator_id=1,
            date_text="29.12.2026",
            time_text="09:00",
        )
        self.assertEqual(selected.due_at.isoformat(), "2026-12-29T08:00:00+00:00")
        core.cancel(draft.id, chat_id=1, creator_id=1)
        with self.assertRaises(TimerDraftError):
            core.confirm(draft.id, chat_id=1, creator_id=1)

    def test_expired_draft_is_rejected(self):
        core = self.core()
        draft = core.propose(chat_id=1, creator_id=1, text="Spät")
        with self.assertRaises(TimerDraftError):
            core.confirm(
                draft.id,
                chat_id=1,
                creator_id=1,
                now=NOW + timedelta(minutes=11),
            )

    def test_private_and_group_permissions(self):
        core = self.core()
        with self.assertRaises(TimerPermissionError):
            core.propose(chat_id=2, creator_id=2, text="Fremd")
        group = core.propose(
            chat_id=-1001, creator_id=1, text="Gruppe", is_group=True
        )
        self.assertTrue(group.text == "Gruppe")
        with self.assertRaises(TimerPermissionError):
            core.propose(
                chat_id=-1002, creator_id=1, text="Fremd", is_group=True
            )

    def test_past_and_ambiguous_local_times_are_rejected(self):
        core = self.core()
        draft = core.propose(chat_id=1, creator_id=1, text="Zeit")
        with self.assertRaises(TimerTimeError):
            core.select_text(
                draft.id,
                chat_id=1,
                creator_id=1,
                date_text="28.12.2026",
                time_text="09:00",
            )
        with self.assertRaises(TimerTimeError):
            core.select_text(
                draft.id,
                chat_id=1,
                creator_id=1,
                date_text="25.10.2026",
                time_text="02:30",
            )

    def test_clear_drafts_keeps_saved_timers(self):
        core = self.core()
        draft = core.propose(chat_id=1, creator_id=1, text="Bleibt")
        core.select_relative(draft.id, chat_id=1, creator_id=1, minutes=30)
        core.confirm(draft.id, chat_id=1, creator_id=1)
        core.propose(chat_id=1, creator_id=1, text="Entwurf")
        self.assertEqual(core.clear_drafts(chat_id=1, creator_id=1), 1)
        self.assertEqual(len(self.store.open_for_chat(1)), 1)


if __name__ == "__main__":
    unittest.main()
