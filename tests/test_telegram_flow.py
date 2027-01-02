import time
import unittest
from copy import copy
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock
from zoneinfo import ZoneInfo

from modules.context import ContextLimitError, TurnResult
from modules.duckling import TimeAnalysis
from modules.reminder_store import ReminderStore
from modules.reminders import (
    OVERVIEW_PAGE_SIZE,
    ReminderDrafts,
    ReminderScheduler,
    callback_cancel,
    callback_delete,
    callback_delete_cancel,
    callback_delete_confirm,
    callback_edit,
    callback_list,
    callback_save,
    parse_callback,
)
from modules.speakers import SpeakerRegistry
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
        self.from_user = SimpleNamespace(id=999)
        self.message_thread_id = None
        self.is_topic_message = False
        self.markup = markup
        self.edits = []

    @property
    def reply_markup(self):
        return self.markup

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
        sent.message_thread_id = self.message_thread_id
        sent.is_topic_message = self.is_topic_message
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
        forum=False,
        topic=False,
    ):
        self.effective_chat = FakeChat(cid, kind)
        self.effective_chat.is_forum = forum
        self.effective_user = FakeUser(uid, is_bot=is_bot)
        self.effective_message = FakeMessage(self.effective_chat, date, message_id)
        self.effective_message.text = text
        self.effective_message.voice = voice
        self.effective_message.document = document
        self.effective_message.reply_to_message = reply_to
        self.effective_message.sender_chat = sender_chat
        self.effective_message.message_thread_id = thread_id
        self.effective_message.is_topic_message = topic


class FakeManager:
    def __init__(self, reply=None, delay=0.0, fail=False):
        self.reply = reply or TurnResult("Hallo!", False, 3, False)
        self.delay = delay
        self.fail = fail
        self.calls = []
        self.speakers = []
        self.resets = []
        self.status_calls = 0

    def send(self, key, text, *, speaker=None):
        self.speakers.append(speaker)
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


def missing_time(status="missing"):
    return TimeResult(status, reason="keine Zeitangabe")


async def run(
    update, manager, *, stt=None, duckling=None, drafts=None, store=None, speakers=None
):
    await _on_update(
        update,
        FakeContext(),
        config(),
        manager,
        stt,
        duckling or FakeDuckling(),
        drafts or ReminderDrafts(),
        store,
        speakers,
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

    async def answer(self, text=None):
        self.notice = text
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


def buttons(sent):
    markup = sent.reply_markup
    return [b.callback_data for row in markup.inline_keyboard for b in row] if markup else []


def forum_update(text, thread=4, uid=1, **kwargs):
    return FakeUpdate(
        text, kind="supergroup", cid=-1001, uid=uid, forum=True, topic=True,
        thread_id=thread, **kwargs,
    )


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

    def make_draft(self, drafts, update, *, due=None):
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
        return item

    async def click(self, sent, data, store, drafts, *, uid=1, edit_fails=False, context=None):
        user = FakeUser(uid=uid)
        query = FakeQuery(sent, user, data, edit_fails=edit_fails)
        update = FakeCallbackUpdate(query, sent.chat, user)
        await _on_callback(update, context or FakeContext(), config(), store, drafts)
        self.assertEqual(query.answers, 1)
        return query

    async def offer(self, update, store, drafts, *, minutes=5):
        await run(
            update, FakeManager(), duckling=FakeDuckling(future_time(minutes)),
            drafts=drafts, store=store,
        )
        sent = update.effective_message.replies[-1][1]
        self.assertIn("Noch nicht gespeichert.", sent.text)
        action, token = parse_callback(buttons(sent)[0])
        self.assertEqual(action, "save")
        return sent, token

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
        action, token = parse_callback(callback_data)
        self.assertEqual(action, "save")
        self.assertEqual(
            buttons(update.effective_message.replies[0][1]),
            [callback_save(token), callback_edit(token), callback_cancel(token)],
        )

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
        manager.send = lambda key, text, *, speaker=None: (_ for _ in ()).throw(ContextLimitError())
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
        self.assertIn("Noch nicht gespeichert", delivered_text(update))
        self.assertIn("🔔 Erinnern", delivered_text(update))
        self.assertIn("/erinnerungen", delivered_text(update))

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
        self.assertIsNone(item.message_thread_id)
        store = self.make_store()
        sent = update.effective_message.replies[0][1]
        await self.click(sent, callback_save(token), store, drafts)
        self.assertEqual(store.find_by_token(token)["text"], transcript)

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

    async def test_group_preview_then_one_click_saves_in_real_topic(self):
        drafts, store = ReminderDrafts(), self.make_store()
        update = forum_update("@helper In 15 Minuten Kaffee.")
        sent, token = await self.offer(update, store, drafts)
        self.assertIn("in der Gruppe", sent.text)
        self.assertEqual(store.count_open(), 0)
        await self.click(sent, callback_save(token), store, drafts)
        row = store.find_by_token(token)
        self.assertEqual(row["message_thread_id"], 4)
        self.assertEqual(row["chat_id"], -1001)
        self.assertEqual(row["creator_id"], 1)
        self.assertEqual(row["text"], "In 15 Minuten Kaffee.")
        self.assertIn("in der Gruppe", sent.text)
        self.assertIn("Erinnerung gespeichert", sent.text)
        self.assertIsNone(sent.reply_markup)

    async def test_group_voice_to_scheduled_delivery_preserves_topic_and_text(self):
        drafts, store = ReminderDrafts(), self.make_store()
        reply = SimpleNamespace(from_user=SimpleNamespace(id=999))
        update = forum_update("", uid=2, voice=FakeMedia(), reply_to=reply)
        transcript = "In fünf Minuten die Wäsche holen."
        when = future_time()
        manager, parser = FakeManager(), FakeDuckling(when)
        await run(
            update, manager, stt=FakeStt(transcript), duckling=parser,
            drafts=drafts, store=store,
        )
        self.assertEqual(len(manager.calls), 1)
        self.assertEqual(manager.calls[0][1], transcript)
        self.assertTrue(manager.speakers[0])
        self.assertEqual(parser.calls, [(transcript, MESSAGE_DATE, ZONE)])
        sent = update.effective_message.replies[0][1]
        self.assertEqual(store.count_open(), 0)
        await self.click(sent, buttons(sent)[0], store, drafts, uid=2)
        self.assertEqual(store.count_open_for(-1001, 4), 1)
        bot = SimpleNamespace(send_message=AsyncMock())
        scheduler = ReminderScheduler(bot, store, config())
        await scheduler.run_once(when.due_utc - timedelta(seconds=1))
        bot.send_message.assert_not_awaited()
        await scheduler.run_once(when.due_utc)
        await scheduler.run_once(when.due_utc + timedelta(seconds=1))
        bot.send_message.assert_awaited_once_with(
            chat_id=-1001, message_thread_id=4, text=f"⏰ Erinnerung\n\n{transcript}"
        )
        self.assertEqual(store.count_open(), 0)

    async def test_non_topic_reply_thread_is_ignored(self):
        drafts, store = ReminderDrafts(), self.make_store()
        for forum, topic in ((False, True), (True, False)):
            update = FakeUpdate(
                "@helper Kaffee", kind="supergroup", cid=-1001,
                thread_id=42, forum=forum, topic=topic,
            )
            sent, token = await self.offer(update, store, drafts)
            await self.click(sent, callback_save(token), store, drafts)
            self.assertIsNone(store.find_by_token(token)["message_thread_id"])

    async def test_confirmation_writes_original_text_once_after_commit(self):
        text = "Kannst du mich in 5min an Bett machen erinnern?"
        drafts, store = ReminderDrafts(), self.make_store()
        sent, token = await self.offer(FakeUpdate(text, message_id=55), store, drafts)
        await self.click(sent, callback_save(token), store, drafts)
        self.assertEqual(store.find_by_token(token)["text"], text)
        self.assertIn("Erinnerung gespeichert", sent.text)
        self.assertIsNone(sent.reply_markup)
        success = sent.text
        await self.click(sent, callback_save(token), store, drafts)
        self.assertEqual(store.count_open(), 1)
        self.assertEqual(sent.text, success)

    async def test_offer_does_not_write_and_ja_does_not_confirm(self):
        drafts, store = ReminderDrafts(), self.make_store()
        await self.offer(FakeUpdate("Erinnere mich in 15 Minuten."), store, drafts)
        self.assertEqual(store.count_open(), 0)
        await run(FakeUpdate("Ja!"), FakeManager(), drafts=drafts, store=store)
        self.assertEqual(store.count_open(), 0)
        self.assertEqual(drafts.count(), 1)

    async def test_cancel_discards_without_database_change(self):
        drafts, store = ReminderDrafts(), self.make_store()
        sent, token = await self.offer(FakeUpdate("In fünf Minuten Kaffee"), store, drafts)
        await self.click(sent, callback_cancel(token), store, drafts)
        self.assertIn("nichts gespeichert", sent.text)
        self.assertIsNone(sent.reply_markup)
        await self.click(sent, callback_save(token), store, drafts)
        self.assertEqual(store.count_open(), 0)
        self.assertEqual(drafts.count(), 0)

    async def test_foreign_group_member_cannot_change_draft(self):
        drafts, store = ReminderDrafts(), self.make_store()
        sent, token = await self.offer(forum_update("@helper Kaffee"), store, drafts)
        for data in buttons(sent):
            for uid in (2, 99):
                query = await self.click(sent, data, store, drafts, uid=uid)
                self.assertEqual(query.edits, [])
        self.assertEqual(drafts.get(token).status, "offered")
        self.assertEqual(store.count_open(), 0)

    async def test_offer_bound_to_chat_message_and_topic(self):
        drafts, store = ReminderDrafts(), self.make_store()
        sent, token = await self.offer(forum_update("@helper Kaffee"), store, drafts)
        for field, value in (("chat", FakeChat()), ("message_id", -1), ("message_thread_id", 9)):
            other = copy(sent)
            setattr(other, field, value)
            query = await self.click(other, callback_save(token), store, drafts)
            self.assertEqual(query.edits, [], field)
            self.assertEqual(store.count_open(), 0, field)
        self.assertIsNotNone(drafts.get(token))

    async def test_expired_unknown_restart_and_legacy_buttons_do_nothing(self):
        drafts, store = ReminderDrafts(), self.make_store()
        sent, token = await self.offer(FakeUpdate("In fünf Minuten Kaffee"), store, drafts)
        drafts.get(token).expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        for data in (callback_save(token), callback_save("unknown"), "r:c:old", "r:y:old"):
            query = await self.click(sent, data, store, drafts)
            self.assertEqual(query.edits, [])
        self.assertEqual(drafts.count(), 0)
        sent, token = await self.offer(FakeUpdate("In fünf Minuten Tee"), store, drafts)
        query = await self.click(sent, callback_save(token), store, ReminderDrafts())
        self.assertEqual(query.edits, [])
        self.assertEqual(store.count_open(), 0)

    async def test_db_error_has_no_success_message(self):
        drafts, store = ReminderDrafts(), FakeStore(fail=True)
        sent, token = await self.offer(FakeUpdate("In fünf Minuten Kaffee"), store, drafts)
        await self.click(sent, callback_save(token), store, drafts)
        self.assertIn("Speicherung fehlgeschlagen", sent.text)
        self.assertNotIn("Erinnerung gespeichert", sent.text)
        self.assertEqual(drafts.get(token).status, "offered")
        self.assertIn(callback_save(token), buttons(sent))
        await self.click(sent, callback_save(token), self.make_store(), drafts)
        self.assertIn("Erinnerung gespeichert", sent.text)
        self.assertEqual(self.store.count_open(), 1)

    async def test_edit_failure_after_commit_does_not_duplicate(self):
        drafts, store = ReminderDrafts(), self.make_store()
        sent, token = await self.offer(FakeUpdate("In fünf Minuten Kaffee"), store, drafts)
        await self.click(sent, callback_save(token), store, drafts, edit_fails=True)
        self.assertEqual(store.count_open(), 1)
        self.assertEqual(drafts.count(), 0)
        query = await self.click(sent, callback_save(token), store, drafts)
        self.assertEqual(store.count_open(), 1)
        self.assertEqual(query.edits, [])

    async def test_text_edit_replaces_buttons_without_changing_deadline(self):
        drafts, store = ReminderDrafts(), self.make_store()
        sent, old = await self.offer(FakeUpdate("In fünf Minuten Bett machen"), store, drafts)
        original_message = copy(sent)
        due, expiry = drafts.get(old).due_utc, drafts.get(old).expires_at
        await self.click(sent, callback_edit(old), store, drafts)
        self.assertIn("als Antwort", sent.text)
        await self.click(sent, callback_save(old), store, drafts)
        self.assertEqual(store.count_open(), 0)
        manager, parser = FakeManager(), FakeDuckling()
        reply = FakeUpdate("Bett machen", reply_to=sent)
        await run(reply, manager, duckling=parser, store=store, drafts=drafts)
        self.assertEqual((manager.calls, parser.calls), ([], []))
        self.assertIn("„Bett machen“", sent.text)
        action, new = parse_callback(buttons(sent)[0])
        self.assertEqual(action, "save")
        self.assertNotEqual(old, new)
        self.assertIsNone(drafts.get(old))
        self.assertEqual(drafts.get(new).due_utc, due)
        self.assertEqual(drafts.get(new).expires_at, expiry)
        for stale in (callback_save(old), callback_cancel(old), callback_edit(old)):
            query = await self.click(original_message, stale, store, drafts)
            self.assertEqual(query.edits, [])
        self.assertEqual(store.count_open(), 0)
        self.assertIsNotNone(drafts.get(new))
        self.assertIn(callback_save(new), buttons(sent))
        await self.click(sent, callback_save(new), store, drafts)
        self.assertEqual(store.find_by_token(new)["text"], "Bett machen")

    async def test_edit_requires_matching_user_message_and_topic(self):
        drafts, store = ReminderDrafts(), self.make_store()
        sent, token = await self.offer(forum_update("@helper Kaffee"), store, drafts)
        await self.click(sent, callback_edit(token), store, drafts)
        other = FakeSent("Andere Nachricht", sent.chat)
        for reply in (
            forum_update("Fremd", uid=2, reply_to=sent),
            forum_update("Falsches Thema", thread=8, reply_to=sent),
            forum_update("Andere Antwort", reply_to=other),
        ):
            await run(reply, FakeManager(), store=store, drafts=drafts)
            self.assertEqual(drafts.get(token).text, "Kaffee")
            self.assertEqual(drafts.get(token).status, "editing")
        await run(forum_update("Tee", reply_to=sent), FakeManager(), store=store, drafts=drafts)
        self.assertIn("„Tee“", sent.text)
        self.assertEqual(store.count_open(), 0)

    async def test_reset_as_reply_is_a_command_and_only_clears_own_topic(self):
        drafts, store = ReminderDrafts(), self.make_store()
        sent, token = await self.offer(forum_update("@helper Kaffee"), store, drafts)
        _, other = await self.offer(forum_update("@helper Tee", thread=8), store, drafts)
        _, foreign = await self.offer(forum_update("@helper Tee", uid=2), store, drafts)
        await self.click(sent, callback_edit(token), store, drafts)
        manager = FakeManager()
        await run(forum_update("/reset", reply_to=sent), manager, store=store, drafts=drafts)
        self.assertEqual([key.thread_id for key in manager.resets], [4])
        self.assertIsNone(drafts.get(token))
        self.assertIsNotNone(drafts.get(other))
        self.assertIsNotNone(drafts.get(foreign))

    async def test_same_name_group_speakers_are_stable_and_parser_sees_no_label(self):
        speakers, manager, parser = SpeakerRegistry(), FakeManager(), FakeDuckling()
        for uid in (1, 2, 1):
            update = forum_update("@helper Hallo", uid=uid)
            await run(update, manager, speakers=speakers, duckling=parser)
        first, second, again = manager.speakers
        self.assertTrue(first and second)
        self.assertEqual(first, again)
        self.assertNotEqual(first, second)
        self.assertEqual(len({key for key, _ in manager.calls}), 1)
        self.assertEqual([text for text, _, _ in parser.calls], ["Hallo"] * 3)
        await run(FakeUpdate("Hallo"), manager, speakers=speakers)
        self.assertIsNone(manager.speakers[-1])

    async def test_overview_paging_only_shows_open_rows_in_current_topic(self):
        store, drafts = self.make_store(), ReminderDrafts()
        for i in range(OVERVIEW_PAGE_SIZE + 1):
            item = self.make_draft(drafts, forum_update(""), due=future_time(i + 1).due_utc)
            item.text = f"Eintrag {i}"
            store.add(item)
        for source in (forum_update("", thread=8), FakeUpdate("")):
            item = self.make_draft(drafts, source)
            item.text = "Falscher Bereich"
            store.add(item)
        item = self.make_draft(drafts, forum_update(""))
        item.text = "Versendet"
        store.mark_sent(store.add(item), datetime.now(timezone.utc))
        update, manager, parser = forum_update("/erinnerungen@helper"), FakeManager(), FakeDuckling()
        await run(update, manager, duckling=parser, store=store, drafts=drafts)
        self.assertEqual((manager.calls, parser.calls), ([], []))
        sent = update.effective_message.replies[0][1]
        self.assertIn("Seite 1/2", sent.text)
        self.assertIn("Eintrag 0", sent.text)
        self.assertNotIn(f"Eintrag {OVERVIEW_PAGE_SIZE}", sent.text)
        self.assertIn(callback_list(1), buttons(sent))
        await self.click(sent, callback_list(1), store, drafts)
        self.assertIn("Seite 2/2", sent.text)
        self.assertIn(f"Eintrag {OVERVIEW_PAGE_SIZE}", sent.text)
        self.assertNotIn("Eintrag 0", sent.text)
        self.assertIn(callback_list(0), buttons(sent))
        await self.click(sent, callback_list(0), store, drafts)
        self.assertIn("Seite 1/2", sent.text)
        self.assertNotIn("Falscher Bereich", sent.text)
        self.assertNotIn("Versendet", sent.text)

    async def test_delete_requires_own_confirmation_and_allows_cancellation(self):
        store, drafts = self.make_store(), ReminderDrafts()
        own = store.add(self.make_draft(drafts, forum_update("")))
        other = store.add(self.make_draft(drafts, forum_update("", uid=2)))
        for cancel in (True, False):
            update = forum_update("/erinnerungen@helper")
            await run(update, FakeManager(), store=store, drafts=drafts)
            sent = update.effective_message.replies[0][1]
            self.assertIn(callback_delete(own), buttons(sent))
            self.assertNotIn(callback_delete(other), buttons(sent))
            await self.click(sent, callback_delete(own), store, drafts)
            self.assertIn("Erinnerung löschen?", sent.text)
            self.assertIsNotNone(store.get(own))
            self.assertIn(callback_delete_confirm(own), buttons(sent))
            self.assertIn(callback_delete_cancel(own), buttons(sent))
            for data in buttons(sent):
                query = await self.click(sent, data, store, drafts, uid=2)
                self.assertEqual(query.edits, [])
            if cancel:
                await self.click(sent, callback_delete_cancel(own), store, drafts)
                self.assertIn("abgebrochen", sent.text)
                self.assertIsNotNone(store.get(own))
            else:
                await self.click(sent, callback_delete_confirm(own), store, drafts)
                self.assertIn("Erinnerung gelöscht", sent.text)
                self.assertIsNone(store.get(own))
            self.assertIsNotNone(store.get(other))

    async def test_delete_confirmation_reports_delivery_race(self):
        store, drafts = self.make_store(), ReminderDrafts()
        own = store.add(self.make_draft(drafts, forum_update("")))
        update = forum_update("/erinnerungen@helper")
        await run(update, FakeManager(), store=store, drafts=drafts)
        sent = update.effective_message.replies[0][1]
        await self.click(sent, callback_delete(own), store, drafts)

        class DeliveringScheduler:
            async def delete_reminder(self, reminder_id, chat_id, user_id, thread_id):
                store.mark_sent(reminder_id, datetime.now(timezone.utc))
                return False

        context = FakeContext()
        context.bot_data = {"reminder_scheduler": DeliveringScheduler()}
        await self.click(
            sent, callback_delete_confirm(own), store, drafts, context=context
        )
        self.assertIn("bereits zugestellt", sent.text)
        self.assertIsNotNone(store.get(own))

    async def test_delete_confirmation_requires_the_matching_preview(self):
        store, drafts = self.make_store(), ReminderDrafts()
        own = store.add(self.make_draft(drafts, FakeUpdate("")))
        update = FakeUpdate("/erinnerungen")
        await run(update, FakeManager(), store=store, drafts=drafts)
        sent = update.effective_message.replies[0][1]
        await self.click(sent, callback_delete_confirm(own), store, drafts)
        self.assertIsNotNone(store.get(own))
        await self.click(sent, callback_delete(own), store, drafts)
        await self.click(sent, callback_delete_cancel(own), store, drafts)
        await self.click(sent, callback_delete_confirm(own), store, drafts)
        self.assertIsNotNone(store.get(own))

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
