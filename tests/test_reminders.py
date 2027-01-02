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

from telegram.error import BadRequest, Forbidden, InvalidToken, NetworkError, RetryAfter

from modules.reminder_store import ReminderStore
from modules.reminders import (
    MAX_TEXT,
    ReminderDrafts,
    ReminderScheduler,
    callback_cancel,
    callback_delete,
    callback_delete_cancel,
    callback_delete_confirm,
    callback_edit,
    callback_list,
    callback_save,
    cancel_text,
    delete_preview_text,
    deleted_text,
    delivery_text,
    expired_text,
    failed_text,
    offer_label,
    offer_text,
    overview_text,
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
        answer_text="Natürliche Antwort",
        now=due_utc - timedelta(minutes=1),
    )


class FakeBot:
    def __init__(self, errors=None, fail_chat=None, gate=None):
        self.errors = list(errors or [])
        self.fail_chat = fail_chat
        self.gate = gate
        self.calls = []

    async def send_message(self, **kwargs):
        self.calls.append(kwargs)
        if self.gate is not None:
            await self.gate.wait()
        if self.errors and (self.fail_chat is None or kwargs["chat_id"] == self.fail_chat):
            error = self.errors.pop(0)
            if error is not None:
                raise error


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
        self.assertIsNotNone(self.store.find_by_token(item.token))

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

    def test_list_open_is_scoped_and_ordered(self):
        first = draft(self.drafts, chat_id=-1001, user_id=1, thread=4, due=BASE + timedelta(hours=2))
        second = draft(self.drafts, chat_id=-1001, user_id=2, thread=4, due=BASE + timedelta(hours=1))
        other = draft(self.drafts, chat_id=-1001, user_id=1, thread=5, due=BASE + timedelta(hours=3))
        self.store.add(first, now=BASE)
        self.store.add(second, now=BASE)
        self.store.add(other, now=BASE)
        rows = self.store.list_open(-1001, 4, limit=10, offset=0)
        self.assertEqual([row["creator_id"] for row in rows], [2, 1])
        self.assertEqual(self.store.count_open_for(-1001, 4), 2)
        self.assertEqual(self.store.count_open_for(-1001, 5), 1)
        self.assertEqual(self.store.list_open(-1001, None, limit=10, offset=0), [])

    def test_delete_requires_creator_chat_and_thread(self):
        item = draft(self.drafts, chat_id=-1001, user_id=1, thread=4)
        reminder_id = self.store.add(item, now=BASE)
        self.assertFalse(self.store.delete_for(reminder_id, -1001, 2, 4))
        self.assertFalse(self.store.delete_for(reminder_id, -1001, 1, 5))
        self.assertTrue(self.store.delete_for(reminder_id, -1001, 1, 4))
        self.assertFalse(self.store.delete_for(reminder_id, -1001, 1, 4))
        self.assertIsNone(self.store.get(reminder_id))

    def test_purge_only_old_sent_rows(self):
        sent_old = draft(self.drafts, text="alt")
        sent_new = draft(self.drafts, text="neu")
        open_item = draft(self.drafts, text="offen")
        failed_item = draft(self.drafts, text="fehler")
        one = self.store.add(sent_old, now=BASE)
        two = self.store.add(sent_new, now=BASE)
        three = self.store.add(open_item, now=BASE)
        four = self.store.add(failed_item, now=BASE)
        self.store.mark_sent(one, BASE - timedelta(days=8))
        self.store.mark_sent(two, BASE - timedelta(days=1))
        self.store.mark_failed(four, BASE - timedelta(days=8), "Forbidden")
        removed = self.store.purge_sent(BASE - timedelta(days=7))
        self.assertEqual(removed, 1)
        self.assertIsNone(self.store.get(one))
        self.assertIsNotNone(self.store.get(two))
        self.assertIsNotNone(self.store.get(three))
        self.assertIsNotNone(self.store.get(four))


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

    def test_direct_confirm_is_one_time(self):
        item = draft(self.drafts)
        claimed = self.drafts.claim_confirm(item.token, BASE)
        self.assertIsNotNone(claimed)
        self.assertIsNone(self.drafts.claim_confirm(item.token, BASE))
        self.drafts.release_confirm(item.token)
        self.assertIsNotNone(self.drafts.claim_confirm(item.token, BASE))

    def test_text_edit_binding_and_expiry(self):
        item = draft(self.drafts)
        self.drafts.attach_offer(item.token, 777)
        self.assertIsNotNone(self.drafts.mark_editing(item.token, BASE))
        self.assertIsNone(self.drafts.update_text(item.token, "", BASE))
        self.assertIsNotNone(
            self.drafts.find_editing(
                chat_id=1,
                user_id=1,
                message_thread_id=None,
                reply_to_message_id=777,
                now=BASE,
            )
        )
        updated = self.drafts.update_text(item.token, "Bett machen", BASE)
        self.assertEqual(updated.text, "Bett machen")
        self.assertEqual(updated.status, "offered")
        self.assertNotEqual(updated.token, item.token)
        self.assertIsNone(self.drafts.claim_confirm(item.token, BASE))
        self.assertEqual(updated.expires_at, item.expires_at)
        self.assertIsNone(
            self.drafts.find_editing(
                chat_id=1,
                user_id=2,
                message_thread_id=None,
                reply_to_message_id=777,
                now=BASE,
            )
        )
        self.assertIsNone(self.drafts.get(updated.token, item.expires_at))

    def test_remove_for_only_matching_user_and_chat(self):
        first = draft(self.drafts, chat_id=-1001, user_id=1)
        second = draft(self.drafts, chat_id=-1001, user_id=2)
        self.assertEqual(self.drafts.remove_for(-1001, 1), 1)
        self.assertIsNone(self.drafts.get(first.token, BASE))
        self.assertIsNotNone(self.drafts.get(second.token, BASE))

    def test_callback_format_and_parse(self):
        token = "abcDEF_123"
        self.assertEqual(parse_callback(callback_save(token)), ("save", token))
        self.assertEqual(parse_callback(callback_edit(token)), ("edit", token))
        self.assertEqual(parse_callback(callback_cancel(token)), ("cancel", token))
        self.assertEqual(parse_callback(callback_list(2)), ("list", "2"))
        self.assertEqual(parse_callback(callback_delete(9)), ("delete", "9"))
        self.assertEqual(parse_callback(callback_delete_confirm(9)), ("delete_confirm", "9"))
        self.assertEqual(parse_callback(callback_delete_cancel(9)), ("delete_cancel", "9"))
        self.assertIsNone(parse_callback("x:s:abc"))
        self.assertIsNone(parse_callback("r:z:abc"))
        self.assertIsNone(parse_callback("r:l:abc"))
        for bad in ("r:l:²", "r:x:9223372036854775808", "r:d:" + "5" * 50):
            self.assertIsNone(parse_callback(bad))
        self.assertLessEqual(len(callback_save("x" * 22)), 64)


class FormattingTests(unittest.TestCase):
    def test_offer_labels_and_texts(self):
        local_now = datetime(2026, 12, 31, 1, 0, tzinfo=ZONE)
        today = datetime(2026, 12, 31, 15, 0, tzinfo=ZONE)
        tomorrow = datetime(2027, 1, 1, 15, 0, tzinfo=ZONE)
        later = datetime(2027, 1, 2, 15, 0, tzinfo=ZONE)
        self.assertIn("Heute, 15:00", offer_label(today.astimezone(timezone.utc), local_now.astimezone(timezone.utc)))
        self.assertIn("Morgen, 15:00", offer_label(tomorrow.astimezone(timezone.utc), local_now.astimezone(timezone.utc)))
        self.assertIn("02.01.2027 · 15:00", offer_label(later.astimezone(timezone.utc), local_now.astimezone(timezone.utc)))

        drafts = ReminderDrafts()
        item = drafts.create(
            chat_id=-1001,
            user_id=1,
            message_thread_id=4,
            source_message_id=2,
            text="Kannst du mich in 5min an Bett machen erinnern?",
            due_utc=today.astimezone(timezone.utc),
            answer_text="Gerne! 😊",
            now=local_now.astimezone(timezone.utc),
        )
        preview = preview_text(item, group=True)
        self.assertIn("Donnerstag, 31.12.2026 · 15:00 Uhr", preview)
        self.assertIn("Kannst du mich in 5min an Bett machen erinnern?", preview)
        self.assertIn("Noch nicht gespeichert.", preview)
        self.assertIn("in der Gruppe", preview)
        self.assertIn("Gerne! 😊", offer_text(item, group=True))
        success = success_text(item.due_utc, "Bett machen", group=True)
        self.assertIn("Erinnerung gespeichert", success)
        self.assertIn("Bett machen", success)
        self.assertIn("31.12.2026 · 15:00", success)
        self.assertIn("Bett machen", delivery_text("Bett machen"))
        self.assertIn("verworfen", cancel_text())
        self.assertIn("abgelaufen", expired_text())
        self.assertIn("fehlgeschlagen", failed_text())
        self.assertIn("gelöscht", deleted_text())
        row = {
            "due_utc": today.astimezone(timezone.utc).isoformat(),
            "text": item.text,
        }
        self.assertIn(item.text, delete_preview_text(row, group=True))

    def test_overview_text_and_page_footer(self):
        now = datetime(2026, 12, 31, 12, 0, tzinfo=timezone.utc)
        rows = [
            {
                "due_utc": (now + timedelta(hours=1)).isoformat(),
                "text": "Bett machen",
                "creator_id": 1,
            },
            {
                "due_utc": (now - timedelta(minutes=1)).isoformat(),
                "text": "Müll rausbringen",
                "creator_id": 2,
            },
            {
                "due_utc": (now + timedelta(days=1)).isoformat(),
                "text": "Werkstatt anrufen",
                "creator_id": 1,
            },
        ]
        text = overview_text(
            rows,
            now=now,
            group=True,
            creator_labels={1: "Anna", 2: "Oli"},
            page=2,
            total=7,
        )
        self.assertIn("Heute 14:00 · Bett machen", text)
        self.assertIn("überfällig", text)
        self.assertIn("Morgen 13:00 · Werkstatt anrufen", text)
        self.assertIn("von Anna", text)
        self.assertIn("von Oli", text)
        self.assertIn("Seite 2/2", text)
        self.assertIn("Keine offenen Erinnerungen", overview_text([], now=now, group=False))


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

    async def test_temporary_error_retries_without_fixed_terminal_limit(self):
        reminder_id = self.add(due=BASE)
        errors = [NetworkError(f"temporary-{index}") for index in range(7)]
        bot = FakeBot(errors=errors)
        scheduler = ReminderScheduler(bot, self.store, CONFIG)
        current = BASE
        for _ in range(7):
            await scheduler.run_once(current)
            row = self.store.get(reminder_id)
            self.assertIsNone(row["failed_at"])
            self.assertIsNotNone(row["next_attempt_at"])
            current = datetime.fromisoformat(row["next_attempt_at"]) + timedelta(seconds=1)
        row = self.store.get(reminder_id)
        self.assertGreaterEqual(row["attempts"], 5)
        self.assertIsNone(row["failed_at"])

    async def test_retry_after_and_permanent_errors(self):
        first = self.add(due=BASE)
        bot = FakeBot(errors=[RetryAfter(timedelta(seconds=7))])
        scheduler = ReminderScheduler(bot, self.store, CONFIG)
        await scheduler.run_once(BASE)
        row = self.store.get(first)
        self.assertEqual(row["last_error"], "retry_after")
        next_attempt = datetime.fromisoformat(row["next_attempt_at"])
        self.assertGreaterEqual(next_attempt, BASE + timedelta(seconds=6))

        second = self.add(chat_id=2, user_id=2, due=BASE, text="Arzt")
        scheduler = ReminderScheduler(
            FakeBot(errors=[Forbidden("blocked")], fail_chat=2),
            self.store,
            CONFIG,
        )
        await scheduler.run_once(BASE + timedelta(minutes=1))
        self.assertIsNotNone(self.store.get(second)["failed_at"])

        third = self.add(due=BASE, text="Thema")
        scheduler = ReminderScheduler(FakeBot(errors=[BadRequest("thread gone")]), self.store, CONFIG)
        await scheduler.run_once(BASE + timedelta(minutes=2))
        self.assertIsNotNone(self.store.get(third)["failed_at"])

    async def test_global_auth_error_does_not_fail_all_rows(self):
        first = self.add(due=BASE, text="eins")
        second = self.add(due=BASE, text="zwei", chat_id=2, user_id=2)
        bot = FakeBot(errors=[InvalidToken("invalid")])
        scheduler = ReminderScheduler(bot, self.store, CONFIG)
        await scheduler.run_once(BASE)
        self.assertEqual(len(bot.calls), 1)
        self.assertIsNone(self.store.get(first)["failed_at"])
        self.assertIsNone(self.store.get(second)["failed_at"])
        await scheduler.run_once(BASE + timedelta(seconds=1))
        self.assertEqual(len(bot.calls), 1)

    async def test_one_error_does_not_stop_other_deliveries(self):
        first = self.add(chat_id=1, user_id=1, due=BASE, text="erste")
        second = self.add(chat_id=2, user_id=2, due=BASE, text="zweite")
        bot = FakeBot(errors=[NetworkError("first"), None], fail_chat=1)
        scheduler = ReminderScheduler(bot, self.store, CONFIG)
        await scheduler.run_once(BASE)
        self.assertEqual(len(bot.calls), 2)
        self.assertEqual(self.store.get(first)["attempts"], 1)
        self.assertIsNotNone(self.store.get(second)["sent_at"])

    async def test_cleanup_removes_only_old_sent_rows(self):
        old = self.add(due=BASE + timedelta(minutes=1), text="alt")
        self.store.mark_sent(old, BASE - timedelta(days=8))
        open_id = self.add(due=BASE + timedelta(hours=1), text="offen")
        failed = self.add(due=BASE + timedelta(hours=1), text="fehler")
        self.store.mark_failed(failed, BASE - timedelta(days=8), "Forbidden")
        bot = FakeBot()
        scheduler = ReminderScheduler(bot, self.store, CONFIG)
        await scheduler.run_once(BASE)
        self.assertIsNone(self.store.get(old))
        self.assertIsNotNone(self.store.get(open_id))
        self.assertIsNotNone(self.store.get(failed))

    async def test_delete_before_delivery_prevents_send(self):
        reminder_id = self.add(due=BASE)
        bot = FakeBot()
        scheduler = ReminderScheduler(bot, self.store, CONFIG)
        self.assertTrue(
            await scheduler.delete_reminder(reminder_id, 1, 1, None)
        )
        await scheduler.run_once(BASE)
        self.assertEqual(bot.calls, [])
        self.assertIsNone(self.store.get(reminder_id))

    async def test_delete_waits_for_delivery_then_releases_lock(self):
        reminder_id = self.add(due=BASE)
        started, release = asyncio.Event(), asyncio.Event()

        class PausingBot:
            async def send_message(self, **kwargs):
                started.set()
                await release.wait()

        scheduler = ReminderScheduler(PausingBot(), self.store, CONFIG)
        delivery = asyncio.create_task(scheduler.run_once(BASE))
        try:
            await asyncio.wait_for(started.wait(), timeout=3)
            deletion = asyncio.create_task(
                scheduler.delete_reminder(reminder_id, 1, 1, None)
            )
            await asyncio.sleep(0)
            self.assertFalse(deletion.done())
        finally:
            release.set()
            await delivery
        self.assertFalse(await deletion)
        self.assertIsNotNone(self.store.get(reminder_id)["sent_at"])
        self.assertNotIn(reminder_id, scheduler._locks)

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
