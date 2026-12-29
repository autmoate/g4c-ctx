import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from modules.timer_bot import TimerBot
from modules.timer_core import TimerCore
from modules.timers_store import TimerDraft, TimerStore

TZ = ZoneInfo("Europe/Berlin")
NOW = datetime(2026, 12, 28, 14, 30, tzinfo=timezone.utc)


class FakeIntent:
    def suggest(self, text, now):
        return SimpleNamespace(
            due_at=NOW + timedelta(minutes=15), status="ok", detail=""
        )


class FakeUser:
    def __init__(self, user_id=1):
        self.id = user_id


class FakeMessage:
    chat_id = 1
    message_id = 99


class FakeQuery:
    def __init__(self, user_id=1, data=""):
        self.from_user = FakeUser(user_id)
        self.message = FakeMessage()
        self.data = data
        self.answers = []
        self.edits = []

    async def answer(self, text=None, show_alert=False):
        self.answers.append((text, show_alert))

    async def edit_message_text(self, text, reply_markup=None):
        self.edits.append((text, reply_markup))


class TimerFlowTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = TimerStore(Path(self.tmp.name) / "timers.sqlite3")
        self.core = TimerCore(
            self.store,
            TZ,
            intent=FakeIntent(),
            allowed_user_ids={1},
            allowed_group_ids={-1001},
            clock=lambda: NOW,
        )
        self.config = SimpleNamespace(
            timezone=TZ,
            allowed_user_ids=frozenset({1}),
            allowed_group_ids=frozenset({-1001}),
        )
        self.bot = TimerBot(self.config, self.store, self.core, None, None)
        self.bot._now = lambda: NOW

    def tearDown(self):
        self.tmp.cleanup()

    async def test_quick_choice_then_confirm(self):
        draft = self.core.propose(chat_id=1, creator_id=1, text="Kaffee")
        query = FakeQuery(data=f"t:q:{draft.id}:5")
        await self.bot._callback(query, query.data)
        self.assertTrue(self.bot.core.list_drafts(chat_id=1, creator_id=1)[0].has_time)
        query = FakeQuery(data=f"t:s:{draft.id}")
        await self.bot._callback(query, query.data)
        self.assertEqual(len(self.store.open_for_chat(1)), 1)

    async def test_edit_requires_creator_and_updates(self):
        timer = self.store.insert(TimerDraft(1, 1, "Kaffee", NOW + timedelta(minutes=5)))
        query = FakeQuery(user_id=2, data=f"t:e:{timer.id}")
        await self.bot._callback(query, query.data)
        self.assertTrue(query.answers[-1][1])

        query = FakeQuery(user_id=1, data=f"t:e:{timer.id}")
        await self.bot._callback(query, query.data)
        token = next(iter(self.bot._edits))
        query = FakeQuery(user_id=1, data=f"t:eq:{token}:30")
        await self.bot._callback(query, query.data)
        query = FakeQuery(user_id=1, data=f"t:es:{token}")
        await self.bot._callback(query, query.data)
        updated = self.store.get_open(1, timer.id)
        self.assertEqual(updated.due_at, NOW + timedelta(minutes=30))

    async def test_delete_requires_confirmation(self):
        timer = self.store.insert(TimerDraft(1, 1, "Kaffee", NOW + timedelta(minutes=5)))
        query = FakeQuery(data=f"t:x:{timer.id}")
        await self.bot._callback(query, query.data)
        token = next(iter(self.bot._deletes))
        query = FakeQuery(data=f"t:xd:{token}")
        await self.bot._callback(query, query.data)
        self.assertIsNone(self.store.get_open(1, timer.id))

    async def test_stale_edit_is_rejected(self):
        timer = self.store.insert(TimerDraft(1, 1, "Kaffee", NOW + timedelta(minutes=5)))
        query = FakeQuery(data=f"t:e:{timer.id}")
        await self.bot._callback(query, query.data)
        token = next(iter(self.bot._edits))
        self.store.update_if_unchanged(
            1, timer.id, "Kaffee", timer.due_at, "Kaffee", timer.due_at + timedelta(minutes=10)
        )
        query = FakeQuery(data=f"t:eq:{token}:30")
        await self.bot._callback(query, query.data)
        query = FakeQuery(data=f"t:es:{token}")
        await self.bot._callback(query, query.data)
        self.assertTrue(query.answers[-1][1])


if __name__ == "__main__":
    unittest.main()
