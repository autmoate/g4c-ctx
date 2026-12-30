import asyncio
import time
import unittest
from datetime import datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from modules.context import ContextLimitError, TurnResult
from modules.diagnostics import TEST_NOTICE
from modules.duckling import TimeAnalysis
from modules.telegram_bot import _DEBUG_USERS, _on_update
from modules.time_resolver import TimeResult

ZONE = ZoneInfo("Europe/Berlin")
MESSAGE_DATE = datetime(2026, 12, 28, 14, 17, tzinfo=ZONE)


class FakeStatus:
    def __init__(self, text):
        self.text = text
        self.edits = []

    async def edit_text(self, text):
        self.text = text
        self.edits.append(text)

    async def delete(self):
        return None


class FakeChat:
    def __init__(self, cid=1, kind="private"):
        self.id = cid
        self.type = kind

    async def send_action(self, action):
        return None


class FakeMessage:
    message_id = 99
    sender_chat = None
    document = None
    voice = None
    audio = None
    text = ""
    date = MESSAGE_DATE

    def __init__(self, chat, date=MESSAGE_DATE):
        self.chat = chat
        self.date = date
        self.reply_to_message = None
        self.replies = []

    async def reply_text(self, text):
        status = FakeStatus(text)
        self.replies.append((text, status))
        return status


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
    ):
        self.effective_chat = FakeChat(cid, kind)
        self.effective_user = FakeUser(uid, is_bot=is_bot)
        self.effective_message = FakeMessage(self.effective_chat, date)
        self.effective_message.text = text
        self.effective_message.voice = voice
        self.effective_message.document = document
        self.effective_message.reply_to_message = reply_to
        self.effective_message.sender_chat = sender_chat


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


def config():
    return SimpleNamespace(
        allowed_user_ids=frozenset({1, 2}),
        allowed_group_ids=frozenset({-1001}),
        context_tokens=4096,
        parakeet_max_seconds=120,
        parakeet_max_bytes=1000000,
    )


def resolved_time():
    return TimeResult(
        "resolved",
        due_utc=datetime(2026, 12, 28, 13, 32, tzinfo=ZoneInfo("UTC")),
        local=datetime(2026, 12, 28, 14, 32, tzinfo=ZONE),
        reason="Dauer ab Nachrichtenzeit",
        candidates=[{"body": "in 15 Minuten"}],
    )


async def run(update, manager, *, stt=None, duckling=None):
    await _on_update(
        update,
        FakeContext(),
        config(),
        manager,
        stt,
        duckling or FakeDuckling(),
    )


def delivered_text(update):
    parts = []
    for text, status in update.effective_message.replies:
        if text == "Einen Moment…":
            parts.append(status.text)
        else:
            parts.append(text)
    return "\n".join(parts)


class TelegramFlowTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        _DEBUG_USERS.clear()

    async def test_fast_text_has_no_placeholder_and_has_test_notice(self):
        update = FakeUpdate("Hallo!")
        manager = FakeManager(TurnResult("Hallo! Wie kann ich helfen?", False, 3, False))
        duckling = FakeDuckling()
        await run(update, manager, duckling=duckling)
        self.assertEqual(len(update.effective_message.replies), 1)
        self.assertIn("Hallo! Wie kann ich helfen?", delivered_text(update))
        self.assertIn(TEST_NOTICE, delivered_text(update))
        self.assertEqual(len(manager.calls), 1)
        self.assertEqual(len(duckling.calls), 1)

    async def test_time_analysis_does_not_create_preview_or_action(self):
        update = FakeUpdate("Erinnere mich in 15 Minuten an den Kaffee.")
        await run(update, FakeManager(), duckling=FakeDuckling(resolved_time()))
        text = delivered_text(update)
        self.assertNotIn("Erinnerung erkannt", text)
        self.assertNotIn("Nur Vorschau", text)
        self.assertIn(TEST_NOTICE, text)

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
        self.assertNotIn(TEST_NOTICE, delivered_text(update))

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

    async def test_debug_toggle_adds_time_analysis_only_when_enabled(self):
        toggle = FakeUpdate("/debug")
        manager = FakeManager()
        await run(toggle, manager)
        self.assertIn("eingeschaltet", delivered_text(toggle))

        update = FakeUpdate("Erinnere mich in 15 Minuten.")
        await run(update, FakeManager(), duckling=FakeDuckling(resolved_time()))
        text = delivered_text(update)
        self.assertIn("🧪 Analyse", text)
        self.assertIn("Zeit: resolved", text)
        self.assertIn("Ziel: 28.12.2026 14:32", text)
        self.assertIn("Duckling: in 15 Minuten", text)
        self.assertNotIn("Entailment", text)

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
        await run(update, FakeManager(), stt=FakeStt(delay=0.02), duckling=FakeDuckling(resolved_time()))
        text = delivered_text(update)
        self.assertIn("Transkript", text)
        self.assertIn("STT:", text)
        self.assertIn("Erinnere mich an den Kaffee.", text)

    async def test_failed_duckling_does_not_break_chat(self):
        update = FakeUpdate("Erinnere mich morgen.")
        await run(update, FakeManager(), duckling=FakeDuckling(fail=True))
        text = delivered_text(update)
        self.assertIn("Hallo!", text)
        self.assertIn(TEST_NOTICE, text)

    async def test_voice_uses_same_path_and_placeholder(self):
        media = FakeMedia()
        update = FakeUpdate(voice=media)
        manager = FakeManager(TurnResult("Kaffee notiert", False, 3, False), delay=1.2)
        stt = FakeStt(delay=0.1)
        duckling = FakeDuckling()
        await run(update, manager, stt=stt, duckling=duckling)
        self.assertEqual(stt.calls[0], (b"test", ".ogg"))
        self.assertEqual(manager.calls[0][1], "Erinnere mich an den Kaffee.")
        self.assertEqual(duckling.calls[0][0], "Erinnere mich an den Kaffee.")
        self.assertEqual(update.effective_message.replies[0][0], "Einen Moment…")
        self.assertIn("Kaffee notiert", update.effective_message.replies[0][1].text)
        self.assertIn(TEST_NOTICE, update.effective_message.replies[0][1].text)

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
        duckling = FakeDuckling(resolved_time())
        await run(update, manager, duckling=duckling)
        self.assertEqual(manager.calls[0][1], "Erinnere mich in 15 Minuten an den Kaffee.")
        self.assertEqual(duckling.calls[0][0], "Erinnere mich in 15 Minuten an den Kaffee.")


if __name__ == "__main__":
    unittest.main()
