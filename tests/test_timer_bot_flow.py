import asyncio
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from modules.dialog import DialogReply, DraftRequest
from modules.timer_bot import TimerBot
from modules.timer_core import TimerCore
from modules.timers_store import TimerStore

TZ = ZoneInfo("Europe/Berlin")
NOW = datetime(2026, 12, 28, 14, 17, tzinfo=timezone.utc)


class FakeStatus:
    def __init__(self, text):
        self.text = text
        self.edits = []

    async def edit_text(self, text, reply_markup=None):
        self.text = text
        self.edits.append((text, reply_markup))


class FakeChat:
    id = 1
    type = "private"

    async def send_action(self, action):
        return None


class FakeMessage:
    chat = FakeChat()
    message_id = 99
    sender_chat = None
    reply_to_message = None
    document = None
    voice = None
    audio = None
    text = ""
    date = NOW

    def __init__(self):
        self.replies = []

    async def reply_text(self, text, reply_markup=None):
        status = FakeStatus(text)
        self.replies.append((text, reply_markup, status))
        return status


class FakeUser:
    id = 1
    is_bot = False
    is_anonymous = False
    username = "person"
    full_name = "Person"


class FakeContext:
    bot = SimpleNamespace(id=999, username="helper")


class FakeUpdate:
    effective_chat = FakeChat()
    effective_user = FakeUser()
    effective_message = None

    def __init__(self, text):
        self.effective_message = FakeMessage()
        self.effective_message.text = text


class FakeDialog:
    def __init__(self, reply=None, delay=0.0, fail=False):
        self.reply = reply
        self.delay = delay
        self.fail = fail
        self.calls = []

    def respond(self, **kwargs):
        self.calls.append(kwargs)
        if self.delay:
            time.sleep(self.delay)
        if self.fail:
            raise RuntimeError("boom")
        return self.reply


class TimerBotFlowTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = TimerStore(Path(self.tmp.name) / "timers.sqlite3")
        self.core = TimerCore(
            self.store,
            TZ,
            allowed_user_ids={1},
            allowed_group_ids={-1001},
            clock=lambda: NOW,
        )
        self.config = SimpleNamespace(
            timezone=TZ,
            allowed_user_ids=frozenset({1}),
            allowed_group_ids=frozenset({-1001}),
            parakeet_max_seconds=120,
            parakeet_max_bytes=1000000,
        )

    def tearDown(self):
        self.tmp.cleanup()

    def bot(self, dialog):
        return TimerBot(
            self.config, self.store, self.core, None, None, None, dialog
        )

    async def test_fast_natural_response_has_no_placeholder(self):
        update = FakeUpdate("Hallo!")
        dialog = FakeDialog(DialogReply(text="Hallo! Wie kann ich helfen?"))
        await self.bot(dialog).on_update(update, FakeContext())
        self.assertEqual(update.effective_message.replies[0][0], "Hallo! Wie kann ich helfen?")
        self.assertNotIn("Einen Moment…", [r[0] for r in update.effective_message.replies])

    async def test_slow_response_uses_one_placeholder_and_draft(self):
        due = NOW + timedelta(minutes=15)
        update = FakeUpdate("In 15 Minuten an den Kaffee.")
        dialog = FakeDialog(
            DialogReply(
                text="Gerne.",
                draft=DraftRequest("Kaffee", due, "AB_JETZT"),
            ),
            delay=1.2,
        )
        await self.bot(dialog).on_update(update, FakeContext())
        replies = update.effective_message.replies
        self.assertEqual(replies[0][0], "Einen Moment…")
        self.assertIn("Kaffee", replies[0][2].text)
        self.assertIn("15:32", replies[0][2].text)
        self.assertEqual(len(self.core.list_drafts(chat_id=1, creator_id=1)), 1)

    async def test_dialog_failure_finishes_placeholder(self):
        update = FakeUpdate("Hallo!")
        dialog = FakeDialog(delay=1.2, fail=True)
        await self.bot(dialog).on_update(update, FakeContext())
        self.assertEqual(update.effective_message.replies[0][0], "Einen Moment…")
        self.assertIn("nicht antworten", update.effective_message.replies[0][2].text)


if __name__ == "__main__":
    unittest.main()
