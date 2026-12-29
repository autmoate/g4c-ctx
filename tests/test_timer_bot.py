import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from modules.timer_bot import (
    TimerDispatcher,
    _draft_keyboard,
    _list_keyboard,
    _list_text,
    _parse_manual,
)
from modules.timer_core import Draft
from modules.timer_time import TimerTimeError
from modules.timers_store import Timer, TimerDraft, TimerStore

TZ = ZoneInfo("Europe/Berlin")
NOW = datetime(2026, 12, 28, 14, 30, tzinfo=timezone.utc)


def timer(timer_id, due, text="Test", creator_id=1, chat_id=1):
    return Timer(timer_id, chat_id, creator_id, text, due, None)


class TimerBotHelperTests(unittest.TestCase):
    def test_manual_format(self):
        day, clock = _parse_manual("29.12.2026 09:05")
        self.assertEqual(day.isoformat(), "2026-12-29")
        self.assertEqual(clock.strftime("%H:%M"), "09:05")
        with self.assertRaises(TimerTimeError):
            _parse_manual("29.12.2026")
        with self.assertRaises(TimerTimeError):
            _parse_manual("29.12 09:05")

    def test_draft_keyboard_contains_confirmation_and_quick_times(self):
        draft = Draft(
            id="abc",
            chat_id=1,
            creator_id=1,
            text="Kaffee",
            due_at=NOW + timedelta(minutes=15),
            created_at=NOW,
            expires_at=NOW + timedelta(minutes=10),
            is_group=False,
        )
        markup = _draft_keyboard(draft)
        data = [button.callback_data for row in markup.inline_keyboard for button in row]
        self.assertIn("t:s:abc", data)
        self.assertIn("t:q:abc:15", data)
        self.assertIn("t:m:abc", data)
        self.assertIn("t:c:abc", data)

        open_draft = Draft(
            id="abc",
            chat_id=1,
            creator_id=1,
            text="Kaffee",
            due_at=None,
            created_at=NOW,
            expires_at=NOW + timedelta(minutes=10),
            is_group=False,
        )
        data = [
            button.callback_data
            for row in _draft_keyboard(open_draft).inline_keyboard
            for button in row
        ]
        self.assertNotIn("t:s:abc", data)
        self.assertIn("t:m:abc", data)

    def test_list_sections_and_creator_buttons(self):
        items = [
            timer(1, NOW - timedelta(minutes=5), "Überfällig"),
            timer(2, NOW + timedelta(minutes=30), "Heute"),
            timer(3, NOW + timedelta(days=1), "Morgen"),
            timer(4, NOW + timedelta(days=4), "Woche"),
            timer(5, NOW + timedelta(days=40), "Später"),
        ]
        text = _list_text(items, TZ, NOW)
        for label in ("Überfällig", "Heute", "Morgen", "Nächste sieben Tage", "Alle offenen Timer"):
            self.assertIn(label, text)
        markup = _list_keyboard(items, 1)
        self.assertIsNotNone(markup)
        data = [button.callback_data for row in markup.inline_keyboard for button in row]
        self.assertIn("t:e:1", data)
        self.assertIn("t:x:1", data)
        self.assertIsNone(_list_keyboard(items, 2))

    def test_list_text_empty(self):
        self.assertEqual(_list_text([], TZ, NOW), "Keine offenen Timer.")


class FakeBot:
    def __init__(self, fail=False):
        self.fail = fail
        self.sent = []

    async def send_message(self, **kwargs):
        if self.fail:
            raise RuntimeError("offline")
        self.sent.append(kwargs)


class DispatcherTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = TimerStore(Path(self.tmp.name) / "timers.sqlite3")
        self.config = SimpleNamespace(
            allowed_user_ids=frozenset({1}),
            allowed_group_ids=frozenset({-1001}),
        )
        self.dispatcher = TimerDispatcher(self.store, self.config)

    def tearDown(self):
        self.tmp.cleanup()

    async def test_due_timer_is_sent_and_marked(self):
        item = self.store.insert(
            TimerDraft(1, 1, "Kaffee", NOW - timedelta(minutes=1))
        )
        bot = FakeBot()
        sent = await self.dispatcher.dispatch_due(bot, NOW)
        self.assertEqual(sent, 1)
        self.assertEqual(len(bot.sent), 1)
        self.assertIn("Kaffee", bot.sent[0]["text"])
        self.assertIsNone(self.store.get_open(1, item.id))
        self.assertEqual(await self.dispatcher.dispatch_due(bot, NOW), 0)

    async def test_unauthorized_chat_is_not_sent(self):
        self.store.insert(TimerDraft(-1002, 1, "Fremd", NOW - timedelta(minutes=1)))
        bot = FakeBot()
        self.assertEqual(await self.dispatcher.dispatch_due(bot, NOW), 0)
        self.assertEqual(bot.sent, [])

    async def test_failure_is_retried_later(self):
        self.store.insert(TimerDraft(1, 1, "Kaffee", NOW - timedelta(minutes=1)))
        bot = FakeBot(fail=True)
        self.assertEqual(await self.dispatcher.dispatch_due(bot, NOW), 0)
        self.assertEqual(await self.dispatcher.dispatch_due(bot, NOW), 0)


if __name__ == "__main__":
    unittest.main()
