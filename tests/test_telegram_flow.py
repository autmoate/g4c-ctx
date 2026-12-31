import asyncio
import time
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from modules.context import ContextLimitError, TurnResult
from modules.duckling import TimeAnalysis
from modules.reminder_store import ReminderStore
from modules.reminders import (
    ReminderDrafts,
    callback_cancel,
    callback_confirm,
    callback_create,
    parse_callback,
    preview_text,
)
from modules.telegram_bot import _DEBUG_USERS, _on_callback, _on_update
from modules.time_resolver import TimeResult

ZONE = ZoneInfo("Europe/Berlin")
MESSAGE_DATE = datetime(2026, 12, 31, 12, 0, tzinfo=timezone.utc)


class FakeSent:
    next_id = 1000

    def __init__(self, text, chat, markup=None):
        FakeSent.next_id += 1
        self.message_id = FakeSent.next_id
        self.text = text
        self.chat = chat
        self.markup = markup
        self.edits = []

    async def edit_text(self, text, reply_markup=None):
        self.text = text
        self.markup = reply_markup
        self.edits.append(text)
        return self

    async def delete(self):
        return None


class FakeChat:
    def __init__(self, cid=1, kind="private"):
        self.id = cid
        self.type = kind

    async def send_action(self, action):
        return None


class FakeMessage:
    sender_chat = None
    document = None
    voice = None
    audio = None
    text = ""
    date = MESSAGE_DATE

    def __init__(self, chat, date=MESSAGE_DATE, message_id=100):
        self.chat = chat
        self.date = date
        self.message_id = message_id
        self.message_thread_id = None
        self.reply_to_message = None
        self.replies = []

    async def reply_text(self, text, reply_markup=None):
        sent = FakeSent(text, self.chat, reply_markup)
        self.replies.append((text, sent))
        return sent


class FakeUser:
    def __init__(self, uid=1, is_bot=False, is_anonymous=False):
        self.id = uid
        self.is_bot = is_bot
        self.is_anonymous = is_anonymous
        self.username = "person"
        self.full_name = "Person"


class FakeContext:
    bot = SimpleNamespace(id=999, username="helper")


class FakeUpdate:
    def __init__(
        self,
        text="",
        *,
        kind="private",
        cid=1,
        uid=1,
        voice=None,
        reply_to=None,
        date=MESSAGE_DATE,
        document=None,
        is_bot=False,
        sender_chat=None,
        message_id=100,
        thread_id=None,
    ):
        self.effective_chat = FakeChat(cid, kind)
        self.effective_user = FakeUser(uid, is_bot=is_bot)
        self.effective_message = FakeMessage(self.effective_chat, date, message_id)
        self.effective_message.text = text
        self.effective_message.voice = voice
        self.effective_message.document = document
        self.effective_message.reply_to_message = reply_to
        self.effective_message.sender_chat = sender_chat
        self.effective_message.message_thread_id = thread_id


class FakeManager:
    def __init__(self, reply=None, delay=0.0, fail=False):
        self.reply = reply or TurnResult("Hallo!", False, 3, False)
        self.delay = delay
        self.fail = fail
        self.calls = []
        self.resets = []
        self.status_calls = 0

    def send(self, key, text):
        self.calls.append((key, text))
        if self.delay:
            time.sleep(self.delay)
        if self.fail:
            raise RuntimeError("boom")
        return self.reply

    def reset(self, key):
        self.resets.append(key)

    def status(self, key):
        self.status_calls += 1
        return 100, 4


class FakeFile:
    def __init__(self, data, path="voice.ogg"):
        self.data = data
        self.file_path = path

    async def download_as_bytearray(self):
        return bytearray(self.data)


class FakeMedia:
    duration = 2
    file_size = 4
    file_path = "voice.ogg"

    def __init__(self):
        self.file_calls = 0

    async def get_file(self):
        self.file_calls += 1
        return FakeFile(b"test", self.file_path)


class FakeStt:
    def __init__(self, transcript="Erinnere mich an den Kaffee.", delay=0.0, fail=False):
        self.transcript = transcript
        self.delay = delay
        self.fail = fail
        self.calls = []

    def transcribe_audio(self, data, suffix):
        self.calls.append((data, suffix))
        if self.delay:
            time.sleep(self.delay)
        if self.fail:
            raise RuntimeError("stt failed")
        return self.transcript


class FakeDuckling:
    def __init__(self, result=None, fail=False, delay=0.0):
        self.result = result or TimeResult("missing", reason="keine Zeitangabe")
        self.fail = fail
        self.delay = delay
        self.calls = []

    def analyze(self, text, reference, zone):
        self.calls.append((text, reference, zone))
        if self.delay:
            time.sleep(self.delay)
        if self.fail:
            raise RuntimeError("duckling failed")
        return TimeAnalysis(self.result, 0.007)


class FakeStore:
    def __init__(self, fail=False):
        self.fail = fail
        self.added = []

    def add(self, draft, now=None):
        self.added.append(draft.token)
        if self.fail:
            raise RuntimeError("db failed")
        return 1


def config():
    return SimpleNamespace(
        allowed_user_ids=frozenset({1, 2}),
        allowed_group_ids=frozenset({-1001}),
        context_tokens=4096,
        parakeet_max_seconds=120,
        parakeet_max_bytes=1000000,
    )


def future_time(minutes=5):
    due = datetime.now(timezone.utc) + timedelta(minutes=minutes)
    return TimeResult(
        "resolved",
        due_utc=due,
        local=due.astimezone(ZONE),
        reason="test",
        candidates=[{"body": f"in {minutes} Minuten", "dim": "time"}],
    )


def resolved_time():
    due = datetime(2026, 12, 31, 14, 32, tzinfo=ZONE).astimezone(timezone.utc)
    return TimeResult(
        "resolved",
        due_utc=due,
        local=due.astimezone(ZONE),
        reason="Dauer ab Nachrichtenzeit",
        candidates=[{"body": "in 15 Minuten"}],
    )


def missing_time(status="missing"):
    return TimeResult(status, reason="keine Zeitangabe")


async def run(update, manager, *, stt=None, duckling=None, drafts=None, store=None):
    await _on_update(
        update,
        FakeContext(),
        config(),
        manager,
        stt,
        duckling or FakeDuckling(),
        drafts or ReminderDrafts(),
    )


def delivered_text(update):
    parts = []
    for text, sent in update.effective_message.replies:
        if text == "Einen Moment…":
            parts.append(sent.text)
        else:
            parts.append(text)
    return "\n".join(parts)


class FakeQuery:
    def __init__(self, message, user, data, edit_fails=False):
        self.message = message
        self.from_user = user
        self.data = data
        self.edit_fails = edit_fails
        self.answers = 0
        self.edits = []

    async def answer(self):
        self.answers += 1

    async def edit_message_text(self, text, reply_markup=None):
        if self.edit_fails:
            raise RuntimeError("edit failed")
        self.edits.append((text, reply_markup))
        self.message.text = text
        self.message.markup = reply_markup


class FakeCallbackUpdate:
    def __init__(self, query, chat, user):
        self.callback_query = query
        self.effective_chat = chat
        self.effective_user = user
        self.effective_message = query.message


async def run_callback(update, store, drafts):
    await _on_callback(update, FakeContext(), config(), store, drafts)


class TelegramFlowTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        _DEBUG_USERS.clear()
        self.tmp = None
        self.store = None

    async def asyncTearDown(self):
        if self.store is not None:
            self.store.close()
        if self.tmp is not None:
            self.tmp.cleanup()

    def make_store(self):
        import tempfile
        from pathlib import Path
        self.tmp = tempfile.TemporaryDirectory()
        self.store = ReminderStore(Path(self.tmp.name) / "reminders.sqlite3")
        return self.store

    def make_draft(self, drafts, update, *, due=None, previewed=False):
        due = due or future_time().due_utc
        item = drafts.create(
            chat_id=update.effective_chat.id,
            user_id=update.effective_user.id,
            message_thread_id=update.effective_message.message_thread_id,
            source_message_id=update.effective_message.message_id,
            text="Kannst du mich in 5min an Bett machen erinnern?",
            due_utc=due,
            now=datetime.now(timezone.utc),
        )
        drafts.attach_offer(item.token, 777)
        if previewed:
            drafts.mark_previewed(item.token)
        return item

    async def test_fast_text_has_no_placeholder_and_no_test_notice(self):
        update = FakeUpdate("Hallo!")
        manager = FakeManager(TurnResult("Hallo! Wie kann ich helfen?", False, 3, False))
        duckling = FakeDuckling()
        await run(update, manager, duckling=duckling)
        self.assertEqual(len(update.effective_message.replies), 1)
        self.assertIn("Hallo! Wie kann ich helfen?", delivered_text(update))
        self.assertNotIn("Testbetrieb", delivered_text(update))
        self.assertEqual(len(manager.calls), 1)
        self.assertEqual(len(duckling.calls), 1)

    async def test_time_offer_is_button_without_write(self):
        update = FakeUpdate("Erinnere mich in 15 Minuten an den Kaffee.")
        drafts = ReminderDrafts()
        store = FakeStore()
        await run(update, FakeManager(), duckling=FakeDuckling(future_time()), drafts=drafts, store=store)
        self.assertEqual(store.added, [])
        self.assertEqual(drafts.count(), 1)
        markup = update.effective_message.replies[0][1].markup
        self.assertIsNotNone(markup)
        callback_data = markup.inline_keyboard[0][0].callback_data
        self.assertEqual(parse_callback(callback_data)[0], "create")

    async def test_notification_with_time_gets_offer(self):
        update = FakeUpdate("Mein Zug fährt morgen um 14 Uhr.")
        drafts = ReminderDrafts()
        await run(update, FakeManager(), duckling=FakeDuckling(future_time()), drafts=drafts)
        self.assertEqual(drafts.count(), 1)

    async def test_duration_only_has_no_offer(self):
        duration_only = TimeResult(
            "resolved",
            due_utc=datetime.now(timezone.utc) + timedelta(days=5),
            local=(datetime.now(timezone.utc) + timedelta(days=5)).astimezone(ZONE),
            candidates=[{"body": "fünf Tage", "dim": "duration"}],
        )
        update = FakeUpdate("Was haben wir für die nächsten fünf Tage besprochen?")
        drafts = ReminderDrafts()
        await run(update, FakeManager(), duckling=FakeDuckling(duration_only), drafts=drafts)
        self.assertEqual(drafts.count(), 0)

    async def test_missing_ambiguous_invalid_and_past_have_no_offer(self):
        for status in ("missing", "ambiguous", "invalid", "incomplete"):
            update = FakeUpdate("Kein klarer Zeitpunkt")
            drafts = ReminderDrafts()
            await run(update, FakeManager(), duckling=FakeDuckling(missing_time(status)), drafts=drafts)
            self.assertEqual(drafts.count(), 0, status)
        past = TimeResult(
            "resolved",
            due_utc=datetime.now(timezone.utc) - timedelta(minutes=1),
            local=(datetime.now(timezone.utc) - timedelta(minutes=1)).astimezone(ZONE),
        )
        update = FakeUpdate("Vorbei")
        drafts = ReminderDrafts()
        await run(update, FakeManager(), duckling=FakeDuckling(past), drafts=drafts)
        self.assertEqual(drafts.count(), 0)

    async def test_slow_text_uses_one_placeholder_and_edit(self):
        update = FakeUpdate("Hallo!")
        manager = FakeManager(TurnResult("Natürliche Antwort", False, 3, False), delay=1.2)
        await run(update, manager)
        replies = update.effective_message.replies
        self.assertEqual(replies[0][0], "Einen Moment…")
        self.assertIn("Natürliche Antwort", replies[0][1].text)
        self.assertEqual(len(replies), 1)

    async def test_generation_error_finishes_placeholder(self):
        update = FakeUpdate("Hallo!")
        manager = FakeManager(delay=1.2, fail=True)
        await run(update, manager)
        self.assertEqual(update.effective_message.replies[0][0], "Einen Moment…")
        self.assertIn("nicht antworten", update.effective_message.replies[0][1].text)

    async def test_context_limit_has_clear_error(self):
        update = FakeUpdate("Hallo!")
        manager = FakeManager()
        manager.send = lambda key, text: (_ for _ in ()).throw(ContextLimitError())
        await run(update, manager)
        self.assertIn("Kontext", delivered_text(update))

    async def test_commands_do_not_call_any_model_or_parser(self):
        update = FakeUpdate("/reset")
        manager = FakeManager()
        duckling = FakeDuckling()
        await run(update, manager, duckling=duckling)
        self.assertEqual(manager.calls, [])
        self.assertEqual(duckling.calls, [])
        self.assertEqual(len(manager.resets), 1)
        self.assertIn("Neues Gespräch", delivered_text(update))

    async def test_status_and_help_do_not_call_models(self):
        for text in ("/status", "/help"):
            update = FakeUpdate(text)
            manager = FakeManager()
            duckling = FakeDuckling()
            await run(update, manager, duckling=duckling)
            self.assertEqual(manager.calls, [])
            self.assertEqual(duckling.calls, [])
            self.assertEqual(manager.status_calls, 1 if text == "/status" else 0)
        self.assertIn("Kontextbudget", delivered_text(update))
        self.assertIn("bestätigte Erinnerungen", delivered_text(update))

    async def test_debug_toggle_adds_offer_reason_only_when_enabled(self):
        toggle = FakeUpdate("/debug")
        await run(toggle, FakeManager())
        self.assertIn("eingeschaltet", delivered_text(toggle))

        update = FakeUpdate("Erinnere mich in 15 Minuten.")
        await run(update, FakeManager(), duckling=FakeDuckling(future_time()))
        text = delivered_text(update)
        self.assertIn("🧪 Analyse", text)
        self.assertIn("Zeit: resolved", text)
        self.assertIn("Angebot: ja", text)

        off = FakeUpdate("/debug")
        await run(off, FakeManager())
        after = FakeUpdate("Hallo!")
        await run(after, FakeManager())
        self.assertNotIn("🧪 Analyse", delivered_text(after))

    async def test_debug_is_bound_to_group_user(self):
        await run(FakeUpdate("/debug@helper", kind="group", cid=-1001, uid=1), FakeManager())
        first = FakeUpdate("@helper Hallo", kind="group", cid=-1001, uid=1)
        second = FakeUpdate("@helper Hallo", kind="group", cid=-1001, uid=2)
        await run(first, FakeManager())
        await run(second, FakeManager())
        self.assertIn("🧪 Analyse", delivered_text(first))
        self.assertNotIn("🧪 Analyse", delivered_text(second))

    async def test_voice_debug_has_transcript_and_stt_latency(self):
        await run(FakeUpdate("/debug"), FakeManager())
        update = FakeUpdate(voice=FakeMedia())
        await run(update, FakeManager(), stt=FakeStt(delay=0.02), duckling=FakeDuckling(future_time()))
        text = delivered_text(update)
        self.assertIn("Transkript", text)
        self.assertIn("STT:", text)
        self.assertIn("Erinnere mich an den Kaffee.", text)

    async def test_failed_duckling_does_not_break_chat(self):
        update = FakeUpdate("Erinnere mich morgen.")
        await run(update, FakeManager(), duckling=FakeDuckling(fail=True))
        self.assertIn("Hallo!", delivered_text(update))

    async def test_voice_uses_same_path_and_placeholder(self):
        media = FakeMedia()
        update = FakeUpdate(voice=media)
        manager = FakeManager(TurnResult("Kaffee notiert", False, 3, False), delay=1.2)
        stt = FakeStt(delay=0.1)
        duckling = FakeDuckling()
        drafts = ReminderDrafts()
        await run(update, manager, stt=stt, duckling=duckling, drafts=drafts)
        self.assertEqual(stt.calls[0], (b"test", ".ogg"))
        self.assertEqual(manager.calls[0][1], "Erinnere mich an den Kaffee.")
        self.assertEqual(duckling.calls[0][0], "Erinnere mich an den Kaffee.")
        self.assertEqual(update.effective_message.replies[0][0], "Einen Moment…")
        self.assertIn("Kaffee notiert", update.effective_message.replies[0][1].text)

    async def test_voice_offer_uses_unchanged_transcript_as_text(self):
        update = FakeUpdate(voice=FakeMedia(), message_id=66, thread_id=3)
        drafts = ReminderDrafts()
        transcript = "Kannst du mich in 5min an Bett machen erinnern?"
        await run(
            update,
            FakeManager(),
            stt=FakeStt(transcript=transcript),
            duckling=FakeDuckling(future_time()),
            drafts=drafts,
        )
        markup = update.effective_message.replies[0][1].markup
        token = parse_callback(markup.inline_keyboard[0][0].callback_data)[1]
        item = drafts.get(token)
        self.assertEqual(item.text, transcript)
        self.assertEqual(item.message_thread_id, 3)

    async def test_original_message_time_is_used_with_delays(self):
        update = FakeUpdate("Erinnere mich in 15 Minuten.", date=MESSAGE_DATE)
        duckling = FakeDuckling()
        manager = FakeManager(delay=0.05)
        await run(update, manager, duckling=duckling)
        self.assertEqual(duckling.calls[0][1], MESSAGE_DATE)
        self.assertEqual(duckling.calls[0][2], ZONE)

    async def test_original_voice_time_survives_stt_delay(self):
        update = FakeUpdate(voice=FakeMedia(), date=MESSAGE_DATE)
        duckling = FakeDuckling()
        await run(update, FakeManager(), stt=FakeStt(delay=0.05), duckling=duckling)
        self.assertEqual(duckling.calls[0][1], MESSAGE_DATE)

    async def test_unauthorized_voice_is_dropped_before_download(self):
        media = FakeMedia()
        update = FakeUpdate(voice=media, uid=99)
        stt = FakeStt()
        duckling = FakeDuckling()
        await run(update, FakeManager(), stt=stt, duckling=duckling)
        self.assertEqual(media.file_calls, 0)
        self.assertEqual(stt.calls, [])
        self.assertEqual(duckling.calls, [])
        self.assertEqual(update.effective_message.replies, [])

    async def test_unaddressed_group_voice_is_dropped_before_download(self):
        media = FakeMedia()
        update = FakeUpdate(voice=media, kind="group", cid=-1001)
        stt = FakeStt()
        await run(update, FakeManager(), stt=stt)
        self.assertEqual(media.file_calls, 0)
        self.assertEqual(stt.calls, [])
        self.assertEqual(update.effective_message.replies, [])

    async def test_unaddressed_group_text_and_command_are_ignored(self):
        for text in ("Hallo", "/reset"):
            update = FakeUpdate(text, kind="group", cid=-1001)
            manager = FakeManager()
            duckling = FakeDuckling()
            await run(update, manager, duckling=duckling)
            self.assertEqual(manager.calls, [])
            self.assertEqual(manager.resets, [])
            self.assertEqual(duckling.calls, [])
            self.assertEqual(update.effective_message.replies, [])

    async def test_group_mention_and_reply_are_addressed(self):
        mentioned = FakeUpdate("@helper Hallo", kind="group", cid=-1001)
        manager = FakeManager()
        await run(mentioned, manager)
        self.assertEqual(manager.calls[0][1], "Hallo")

        reply = SimpleNamespace(from_user=SimpleNamespace(id=999))
        reply_voice = FakeUpdate(voice=FakeMedia(), kind="group", cid=-1001, reply_to=reply)
        stt = FakeStt()
        await run(reply_voice, FakeManager(), stt=stt)
        self.assertEqual(len(stt.calls), 1)

    async def test_group_command_for_other_bot_and_foreign_reply_are_ignored(self):
        other = FakeUpdate("/status@other", kind="group", cid=-1001)
        manager = FakeManager()
        await run(other, manager)
        self.assertEqual(manager.status_calls, 0)
        self.assertEqual(other.effective_message.replies, [])

        foreign_reply = SimpleNamespace(from_user=SimpleNamespace(id=5))
        update = FakeUpdate("Hallo", kind="group", cid=-1001, reply_to=foreign_reply)
        manager = FakeManager()
        await run(update, manager)
        self.assertEqual(manager.calls, [])
        self.assertEqual(update.effective_message.replies, [])

    async def test_group_status_command_needs_addressing(self):
        update = FakeUpdate("/status@helper", kind="group", cid=-1001)
        manager = FakeManager()
        await run(update, manager)
        self.assertEqual(manager.status_calls, 1)
        self.assertIn("Kontextbudget", delivered_text(update))

    async def test_group_offer_preview_and_confirm(self):
        update = FakeUpdate(
            "@helper Erinnere mich in 15 Minuten an den Kaffee.",
            kind="group", cid=-1001, uid=1, thread_id=4,
        )
        drafts = ReminderDrafts()
        store = self.make_store()
        await run(update, FakeManager(), duckling=FakeDuckling(future_time()), drafts=drafts)
        markup = update.effective_message.replies[0][1].markup
        create_data = markup.inline_keyboard[0][0].callback_data
        sent = update.effective_message.replies[0][1]
        query = FakeQuery(sent, update.effective_user, create_data)
        callback_update = FakeCallbackUpdate(query, update.effective_chat, update.effective_user)
        await run_callback(callback_update, store, drafts)
        preview = query.edits[-1][0]
        self.assertIn("in dieser Gruppe", preview)
        self.assertEqual(store.count_open(), 0)
        confirm_data = query.edits[-1][1].inline_keyboard[0][0].callback_data
        query.data = confirm_data
        await run_callback(callback_update, store, drafts)
        self.assertEqual(store.count_open(), 1)
        self.assertIn("in der Gruppe", query.message.text)
        self.assertEqual(store.due(datetime.now(timezone.utc) + timedelta(minutes=10))[0]["message_thread_id"], 4)

    async def test_confirmation_writes_original_text_after_commit(self):
        update = FakeUpdate("Kannst du mich in 5min an Bett machen erinnern?", message_id=55)
        drafts = ReminderDrafts()
        store = self.make_store()
        await run(update, FakeManager(), duckling=FakeDuckling(future_time()), drafts=drafts)
        sent = update.effective_message.replies[0][1]
        create_data = sent.markup.inline_keyboard[0][0].callback_data
        query = FakeQuery(sent, update.effective_user, create_data)
        callback_update = FakeCallbackUpdate(query, update.effective_chat, update.effective_user)
        await run_callback(callback_update, store, drafts)
        confirm_data = query.edits[-1][1].inline_keyboard[0][0].callback_data
        query.data = confirm_data
        await run_callback(callback_update, store, drafts)
        rows = store.due(datetime.now(timezone.utc) + timedelta(minutes=10))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["text"], "Kannst du mich in 5min an Bett machen erinnern?")
        self.assertIn("Erinnerung gespeichert", query.message.text)
        self.assertIsNone(query.message.markup)

    async def test_offer_does_not_write_and_ja_does_not_confirm(self):
        drafts = ReminderDrafts()
        store = self.make_store()
        update = FakeUpdate("Erinnere mich in 15 Minuten an den Kaffee.")
        await run(update, FakeManager(), duckling=FakeDuckling(future_time()), drafts=drafts)
        self.assertEqual(store.count_open(), 0)
        ja = FakeUpdate("Ja!")
        await run(ja, FakeManager(), drafts=drafts)
        self.assertEqual(store.count_open(), 0)
        self.assertEqual(drafts.count(), 1)

    async def test_cancel_discards_without_database_change(self):
        update = FakeUpdate("Erinnere mich in 15 Minuten an den Kaffee.")
        drafts = ReminderDrafts()
        store = self.make_store()
        await run(update, FakeManager(), duckling=FakeDuckling(future_time()), drafts=drafts)
        sent = update.effective_message.replies[0][1]
        create_data = sent.markup.inline_keyboard[0][0].callback_data
        query = FakeQuery(sent, update.effective_user, create_data)
        callback_update = FakeCallbackUpdate(query, update.effective_chat, update.effective_user)
        await run_callback(callback_update, store, drafts)
        cancel_data = query.edits[-1][1].inline_keyboard[0][1].callback_data
        query.data = cancel_data
        await run_callback(callback_update, store, drafts)
        self.assertEqual(store.count_open(), 0)
        self.assertEqual(drafts.count(), 0)
        self.assertIn("nichts gespeichert", query.message.text)
        self.assertIsNone(query.message.markup)

    async def test_foreign_group_member_cannot_click_confirm(self):
        update = FakeUpdate(
            "@helper Erinnere mich in 15 Minuten an den Kaffee.",
            kind="group", cid=-1001, uid=1,
        )
        drafts = ReminderDrafts()
        store = self.make_store()
        await run(update, FakeManager(), duckling=FakeDuckling(future_time()), drafts=drafts)
        sent = update.effective_message.replies[0][1]
        create_data = sent.markup.inline_keyboard[0][0].callback_data
        query = FakeQuery(sent, FakeUser(uid=2), create_data)
        callback_update = FakeCallbackUpdate(query, update.effective_chat, FakeUser(uid=2))
        await run_callback(callback_update, store, drafts)
        self.assertEqual(query.edits, [])
        self.assertEqual(store.count_open(), 0)
        self.assertEqual(drafts.count(), 1)

    async def test_expired_and_unknown_buttons_do_nothing(self):
        update = FakeUpdate("Erinnere mich in 15 Minuten.")
        drafts = ReminderDrafts()
        store = self.make_store()
        item = drafts.create(
            chat_id=1,
            user_id=1,
            message_thread_id=None,
            source_message_id=1,
            text="x",
            due_utc=datetime.now(timezone.utc) + timedelta(minutes=5),
            now=datetime.now(timezone.utc) - timedelta(minutes=20),
        )
        drafts.attach_offer(item.token, 777)
        query = FakeQuery(FakeSent("alt", update.effective_chat), update.effective_user, callback_create(item.token))
        query.message.message_id = 777
        callback_update = FakeCallbackUpdate(query, update.effective_chat, update.effective_user)
        await run_callback(callback_update, store, drafts)
        self.assertEqual(query.edits, [])
        self.assertEqual(drafts.count(), 0)

    async def test_unknown_button_after_restart_does_nothing(self):
        update = FakeUpdate("Erinnere mich in 15 Minuten.")
        drafts = ReminderDrafts()
        store = self.make_store()
        query = FakeQuery(FakeSent("alt", update.effective_chat), update.effective_user, callback_create("unknown"))
        query.message.message_id = 777
        callback_update = FakeCallbackUpdate(query, update.effective_chat, update.effective_user)
        await run_callback(callback_update, store, drafts)
        self.assertEqual(query.edits, [])

    async def test_db_error_has_no_success_message(self):
        update = FakeUpdate("Erinnere mich in 15 Minuten.")
        drafts = ReminderDrafts()
        item = self.make_draft(drafts, update, previewed=True)
        query = FakeQuery(FakeSent("preview", update.effective_chat), update.effective_user, callback_confirm(item.token))
        query.message.message_id = 777
        callback_update = FakeCallbackUpdate(query, update.effective_chat, update.effective_user)
        store = FakeStore(fail=True)
        await run_callback(callback_update, store, drafts)
        self.assertIn("Speichern fehlgeschlagen", query.message.text)
        self.assertIsNotNone(drafts.get(item.token))

    async def test_edit_failure_after_commit_does_not_duplicate(self):
        update = FakeUpdate("Erinnere mich in 15 Minuten.")
        drafts = ReminderDrafts()
        store = self.make_store()
        item = self.make_draft(drafts, update, previewed=True)
        query = FakeQuery(FakeSent("preview", update.effective_chat), update.effective_user, callback_confirm(item.token), edit_fails=True)
        query.message.message_id = 777
        callback_update = FakeCallbackUpdate(query, update.effective_chat, update.effective_user)
        await run_callback(callback_update, store, drafts)
        self.assertEqual(store.count_open(), 1)
        self.assertEqual(drafts.count(), 0)

    async def test_two_drafts_are_independent(self):
        drafts = ReminderDrafts()
        first = FakeUpdate("Erinnere mich in 15 Minuten.")
        second = FakeUpdate("Erinnere mich in 20 Minuten.")
        await run(first, FakeManager(), duckling=FakeDuckling(future_time(15)), drafts=drafts)
        await run(second, FakeManager(), duckling=FakeDuckling(future_time(20)), drafts=drafts)
        self.assertEqual(drafts.count(), 2)
        one = first.effective_message.replies[0][1].markup.inline_keyboard[0][0].callback_data
        two = second.effective_message.replies[0][1].markup.inline_keyboard[0][0].callback_data
        self.assertNotEqual(one, two)

    async def test_reset_keeps_confirmed_reminders_and_drops_open_drafts(self):
        drafts = ReminderDrafts()
        store = self.make_store()
        update = FakeUpdate("Erinnere mich in 15 Minuten.")
        await run(update, FakeManager(), duckling=FakeDuckling(future_time()), drafts=drafts)
        item = self.make_draft(drafts, update)
        store.add(item, now=datetime.now(timezone.utc))
        reset = FakeUpdate("/reset")
        await run(reset, FakeManager(), drafts=drafts, store=store)
        self.assertEqual(store.count_open(), 1)
        self.assertEqual(drafts.count(), 0)

    async def test_unknown_group_and_unknown_user_are_ignored(self):
        for update in (
            FakeUpdate("@helper Hallo", kind="group", cid=-1002),
            FakeUpdate("@helper Hallo", kind="group", cid=-1001, uid=99),
        ):
            manager = FakeManager()
            duckling = FakeDuckling()
            await run(update, manager, duckling=duckling)
            self.assertEqual(manager.calls, [])
            self.assertEqual(duckling.calls, [])
            self.assertEqual(update.effective_message.replies, [])

    async def test_document_is_not_parsed_or_generated(self):
        update = FakeUpdate("", document=SimpleNamespace(file_id="x"))
        manager = FakeManager()
        duckling = FakeDuckling()
        await run(update, manager, duckling=duckling)
        self.assertEqual(manager.calls, [])
        self.assertEqual(duckling.calls, [])
        self.assertIn("Dokumente", delivered_text(update))

    async def test_voice_stt_failure_is_reported_without_model_calls(self):
        update = FakeUpdate(voice=FakeMedia())
        manager = FakeManager()
        duckling = FakeDuckling()
        await run(update, manager, stt=FakeStt(fail=True), duckling=duckling)
        self.assertEqual(manager.calls, [])
        self.assertEqual(duckling.calls, [])
        self.assertIn("konnte nicht verarbeitet", delivered_text(update))

    async def test_model_receives_only_original_input(self):
        update = FakeUpdate("Erinnere mich in 15 Minuten an den Kaffee.")
        manager = FakeManager()
        duckling = FakeDuckling(future_time())
        await run(update, manager, duckling=duckling)
        self.assertEqual(manager.calls[0][1], "Erinnere mich in 15 Minuten an den Kaffee.")
        self.assertEqual(duckling.calls[0][0], "Erinnere mich in 15 Minuten an den Kaffee.")


if __name__ == "__main__":
    unittest.main()
