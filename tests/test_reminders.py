import asyncio
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from telegram.error import Forbidden, NetworkError, RetryAfter

from modules.reminder_store import ReminderStore
from modules.reminders import (
    ReminderDrafts,
    ReminderScheduler,
    callback_cancel,
    callback_confirm,
    callback_create,
    cancel_text,
    delivery_text,
    offer_label,
    parse_callback,
    preview_text,
    success_text,
)
from modules.time_resolver import TimeResult

ZONE = ZoneInfo("Europe/Berlin")
BASE = datetime(2026, 12, 31, 12, 0, tzinfo=timezone.utc)
CONFIG = SimpleNamespace(
    allowed_user_ids=frozenset({1, 2}),
    allowed_group_ids=frozenset({-1001}),
)


def draft(drafts, *, chat_id=1, user_id=1, due=None, thread=None, text="Kaffee"):
    due_utc = due or BASE + timedelta(minutes=5)
    return drafts.create(
        chat_id=chat_id,
        user_id=user_id,
        message_thread_id=thread,
        source_message_id=77,
        text=text,
        due_utc=due_utc,
        now=due_utc - timedelta(minutes=1),
    )


class FakeBot:
    def __init__(self, error=None, fail_chat=None):
        self.error = error
        self.fail_chat = fail_chat
        self.calls = []

    async def send_message(self, **kwargs):
        self.calls.append(kwargs)
        if self.error is not None and (self.fail_chat is None or kwargs["chat_id"] == self.fail_chat):
            raise self.error


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "state" / "reminders.sqlite3"
        self.store = ReminderStore(self.path)
        self.drafts = ReminderDrafts()

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def test_permissions_and_unique_draft_token(self):
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.path.parent.stat().st_mode), 0o700)
        item = draft(self.drafts)
        first = self.store.add(item, now=BASE)
        self.assertIsNotNone(first)
        self.assertIsNone(self.store.add(item, now=BASE))
        self.assertEqual(self.store.count_open(), 1)

    def test_due_and_mark_sent(self):
        item = draft(self.drafts, due=BASE + timedelta(minutes=5))
        reminder_id = self.store.add(item, now=BASE)
        self.assertEqual(self.store.due(BASE), [])
        self.assertEqual(len(self.store.due(BASE + timedelta(minutes=6))), 1)
        self.store.mark_sent(reminder_id, BASE + timedelta(minutes=6))
        self.assertEqual(self.store.due(BASE + timedelta(minutes=7)), [])
        row = self.store.get(reminder_id)
        self.assertIsNotNone(row["sent_at"])

    def test_persistence_across_processes(self):
        item = draft(self.drafts, due=BASE + timedelta(minutes=5))
        self.store.add(item, now=BASE)
        self.store.close()
        code = (
            "import sys\n"
            "from modules.reminder_store import ReminderStore\n"
            "store = ReminderStore(sys.argv[1])\n"
            "print(store.count_open())\n"
            "store.close()\n"
        )
        result = subprocess.run(
            [sys.executable, "-c", code, str(self.path)],
            cwd=Path(__file__).resolve().parents[1],
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertEqual(result.stdout.strip(), "1")
        self.store = ReminderStore(self.path)

    def test_retry_and_failure_fields(self):
        item = draft(self.drafts, due=BASE)
        reminder_id = self.store.add(item, now=BASE - timedelta(minutes=1))
        self.store.schedule_retry(reminder_id, BASE + timedelta(seconds=5), "NetworkError")
        row = self.store.get(reminder_id)
        self.assertEqual(row["attempts"], 1)
        self.assertEqual(self.store.due(BASE), [])
        self.assertEqual(len(self.store.due(BASE + timedelta(seconds=6))), 1)
        self.store.mark_failed(reminder_id, BASE + timedelta(seconds=6), "Forbidden")
        self.assertEqual(self.store.due(BASE + timedelta(minutes=1)), [])


class DraftTests(unittest.TestCase):
    def setUp(self):
        self.drafts = ReminderDrafts(max_drafts=2, ttl=timedelta(minutes=10))

    def test_expiry_limits_and_binding(self):
        one = draft(self.drafts)
        two = draft(self.drafts)
        three = draft(self.drafts)
        self.assertEqual(self.drafts.count(BASE), 2)
        self.assertIsNone(self.drafts.get(one.token, BASE))
        self.assertIsNotNone(self.drafts.get(three.token, BASE))
        self.drafts.attach_offer(two.token, 999)
        self.assertEqual(self.drafts.get(two.token, BASE).offer_message_id, 999)

    def test_preview_confirm_is_one_time(self):
        item = draft(self.drafts)
        self.assertEqual(self.drafts.claim_confirm(item.token, BASE), None)
        self.assertIsNotNone(self.drafts.mark_previewed(item.token, BASE))
        claimed = self.drafts.claim_confirm(item.token, BASE)
        self.assertIsNotNone(claimed)
        self.assertIsNone(self.drafts.claim_confirm(item.token, BASE))

    def test_expired_draft_is_removed(self):
        item = self.drafts.create(
            chat_id=1,
            user_id=1,
            message_thread_id=None,
            source_message_id=1,
            text="x",
            due_utc=BASE + timedelta(hours=1),
            now=BASE,
        )
        self.assertIsNone(self.drafts.get(item.token, BASE + timedelta(minutes=11)))
        self.assertEqual(self.drafts.count(BASE + timedelta(minutes=11)), 0)

    def test_remove_for_only_matching_user_and_chat(self):
        first = draft(self.drafts, chat_id=-1001, user_id=1)
        second = draft(self.drafts, chat_id=-1001, user_id=2)
        self.assertEqual(self.drafts.remove_for(-1001, 1), 1)
        self.assertIsNone(self.drafts.get(first.token, BASE))
        self.assertIsNotNone(self.drafts.get(second.token, BASE))

    def test_callback_format_and_parse(self):
        token = "abcDEF_123"
        self.assertEqual(parse_callback(callback_create(token)), ("create", token))
        self.assertEqual(parse_callback(callback_confirm(token)), ("confirm", token))
        self.assertEqual(parse_callback(callback_cancel(token)), ("cancel", token))
        self.assertIsNone(parse_callback("x:c:abc"))
        self.assertIsNone(parse_callback("r:z:abc"))


class FormattingTests(unittest.TestCase):
    def test_offer_labels_and_texts(self):
        local_now = datetime(2026, 12, 31, 1, 0, tzinfo=ZONE)
        today = datetime(2026, 12, 31, 15, 0, tzinfo=ZONE)
        tomorrow = datetime(2027, 1, 1, 15, 0, tzinfo=ZONE)
        later = datetime(2027, 1, 2, 15, 0, tzinfo=ZONE)
        self.assertIn("Heute um 15:00", offer_label(today.astimezone(timezone.utc), local_now.astimezone(timezone.utc)))
        self.assertIn("Morgen um 15:00", offer_label(tomorrow.astimezone(timezone.utc), local_now.astimezone(timezone.utc)))
        self.assertIn("02.01. · 15:00", offer_label(later.astimezone(timezone.utc), local_now.astimezone(timezone.utc)))

        drafts = ReminderDrafts()
        item = drafts.create(
            chat_id=-1001,
            user_id=1,
            message_thread_id=4,
            source_message_id=2,
            text="Kannst du mich in 5min an Bett machen erinnern?",
            due_utc=today.astimezone(timezone.utc),
            now=local_now.astimezone(timezone.utc),
        )
        preview = preview_text(item, group=True)
        self.assertIn("Erinnerung erstellen", preview)
        self.assertIn("Donnerstag, 31.12.2026", preview)
        self.assertIn("Kannst du mich in 5min an Bett machen erinnern?", preview)
        self.assertIn("in dieser Gruppe", preview)
        self.assertIn("31.12.2026 · 15:00", success_text(item.due_utc, group=True))
        self.assertIn("Kannst du mich", delivery_text(item.text))
        self.assertIn("nichts gespeichert", cancel_text())


class SchedulerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = ReminderStore(Path(self.tmp.name) / "reminders.sqlite3")
        self.drafts = ReminderDrafts()

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def add(self, *, chat_id=1, user_id=1, due=None, thread=None, text="Kaffee"):
        item = draft(
            self.drafts,
            chat_id=chat_id,
            user_id=user_id,
            due=due,
            thread=thread,
            text=text,
        )
        return self.store.add(item, now=BASE - timedelta(minutes=1))

    async def test_not_due_is_not_sent(self):
        self.add(due=BASE + timedelta(minutes=5))
        bot = FakeBot()
        scheduler = ReminderScheduler(bot, self.store, CONFIG)
        await scheduler.run_once(BASE)
        self.assertEqual(bot.calls, [])
        self.assertEqual(self.store.count_open(), 1)

    async def test_due_is_sent_once_and_marked(self):
        reminder_id = self.add(due=BASE, thread=4)
        bot = FakeBot()
        scheduler = ReminderScheduler(bot, self.store, CONFIG)
        await scheduler.run_once(BASE)
        await scheduler.run_once(BASE + timedelta(seconds=1))
        self.assertEqual(len(bot.calls), 1)
        self.assertEqual(bot.calls[0]["chat_id"], 1)
        self.assertEqual(bot.calls[0]["message_thread_id"], 4)
        self.assertIn("Kaffee", bot.calls[0]["text"])
        self.assertIsNotNone(self.store.get(reminder_id)["sent_at"])

    async def test_revoked_permission_prevents_delivery(self):
        reminder_id = self.add(due=BASE)
        bot = FakeBot()
        config = SimpleNamespace(allowed_user_ids=frozenset({2}), allowed_group_ids=frozenset())
        scheduler = ReminderScheduler(bot, self.store, config)
        await scheduler.run_once(BASE)
        self.assertEqual(bot.calls, [])
        row = self.store.get(reminder_id)
        self.assertIsNotNone(row["failed_at"])
        self.assertEqual(row["last_error"], "not_authorized")

    async def test_group_requires_group_and_user_permission(self):
        self.add(chat_id=-1001, user_id=1, due=BASE)
        bot = FakeBot()
        scheduler = ReminderScheduler(bot, self.store, CONFIG)
        await scheduler.run_once(BASE)
        self.assertEqual(len(bot.calls), 1)
        self.assertEqual(bot.calls[0]["chat_id"], -1001)

    async def test_temporary_error_retries_with_backoff(self):
        reminder_id = self.add(due=BASE)
        bot = FakeBot(NetworkError("temporary"))
        scheduler = ReminderScheduler(bot, self.store, CONFIG)
        await scheduler.run_once(BASE)
        self.assertEqual(len(bot.calls), 1)
        row = self.store.get(reminder_id)
        self.assertEqual(row["attempts"], 1)
        self.assertIsNone(row["failed_at"])
        await scheduler.run_once(BASE + timedelta(seconds=1))
        self.assertEqual(len(bot.calls), 1)
        await scheduler.run_once(BASE + timedelta(seconds=3))
        self.assertEqual(len(bot.calls), 2)

    async def test_retry_after_and_permanent_error(self):
        first = self.add(due=BASE)
        scheduler = ReminderScheduler(FakeBot(RetryAfter(3)), self.store, CONFIG)
        await scheduler.run_once(BASE)
        self.assertIn("retry_after", self.store.get(first)["last_error"])

        second = self.add(due=BASE, text="Arzt")
        scheduler = ReminderScheduler(FakeBot(Forbidden("blocked")), self.store, CONFIG)
        await scheduler.run_once(BASE + timedelta(minutes=1))
        self.assertIsNotNone(self.store.get(second)["failed_at"])

    async def test_one_error_does_not_stop_other_deliveries(self):
        first = self.add(chat_id=1, user_id=1, due=BASE, text="erste")
        second = self.add(chat_id=2, user_id=2, due=BASE, text="zweite")
        bot = FakeBot(NetworkError("first"), fail_chat=1)
        scheduler = ReminderScheduler(bot, self.store, CONFIG)
        await scheduler.run_once(BASE)
        self.assertEqual(len(bot.calls), 2)
        self.assertEqual(self.store.get(first)["attempts"], 1)
        self.assertIsNotNone(self.store.get(second)["sent_at"])

    async def test_overdue_survives_reopen_and_loop_runs(self):
        due = datetime.now(timezone.utc) - timedelta(minutes=1)
        self.add(due=due)
        self.store.close()
        self.store = ReminderStore(Path(self.tmp.name) / "reminders.sqlite3")
        bot = FakeBot()
        scheduler = ReminderScheduler(bot, self.store, CONFIG, interval=0.01)
        task = asyncio.create_task(scheduler.run())
        for _ in range(20):
            await asyncio.sleep(0.01)
            if bot.calls:
                break
        scheduler.stop()
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        self.assertEqual(len(bot.calls), 1)


if __name__ == "__main__":
    unittest.main()
