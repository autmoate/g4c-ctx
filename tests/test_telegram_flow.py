import asyncio
import time
import unittest
from types import SimpleNamespace

from modules.context import ContextLimitError, TurnResult
from modules.telegram_bot import _on_update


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
    date = None

    def __init__(self):
        self.replies = []

    async def reply_text(self, text):
        status = FakeStatus(text)
        self.replies.append((text, status))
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

    def __init__(self, text="", voice=None):
        self.effective_message = FakeMessage()
        self.effective_message.text = text
        self.effective_message.voice = voice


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

    async def get_file(self):
        return FakeFile(b"test", self.file_path)


class FakeStt:
    def __init__(self, transcript="Erinnere mich an den Kaffee.", delay=0.0):
        self.transcript = transcript
        self.delay = delay
        self.calls = []

    def transcribe_audio(self, data, suffix):
        self.calls.append((data, suffix))
        if self.delay:
            time.sleep(self.delay)
        return self.transcript


class TelegramFlowTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.config = SimpleNamespace(
            allowed_user_ids=frozenset({1}),
            allowed_group_ids=frozenset({-1001}),
            context_tokens=4096,
            parakeet_max_seconds=120,
            parakeet_max_bytes=1000000,
        )

    async def test_fast_text_has_no_placeholder(self):
        update = FakeUpdate("Hallo!")
        manager = FakeManager(TurnResult("Hallo! Wie kann ich helfen?", False, 3, False))
        await _on_update(update, FakeContext(), self.config, manager, None)
        self.assertEqual(update.effective_message.replies[0][0], "Hallo! Wie kann ich helfen?")
        self.assertNotIn("Einen Moment…", [r[0] for r in update.effective_message.replies])

    async def test_slow_text_uses_one_placeholder_and_edit(self):
        update = FakeUpdate("Hallo!")
        manager = FakeManager(TurnResult("Natürliche Antwort", False, 3, False), delay=1.2)
        await _on_update(update, FakeContext(), self.config, manager, None)
        replies = update.effective_message.replies
        self.assertEqual(replies[0][0], "Einen Moment…")
        self.assertEqual(replies[0][1].text, "Natürliche Antwort")
        self.assertEqual(len(replies), 1)

    async def test_generation_error_finishes_placeholder(self):
        update = FakeUpdate("Hallo!")
        manager = FakeManager(delay=1.2, fail=True)
        await _on_update(update, FakeContext(), self.config, manager, None)
        self.assertEqual(update.effective_message.replies[0][0], "Einen Moment…")
        self.assertIn("nicht antworten", update.effective_message.replies[0][1].text)

    async def test_context_limit_has_clear_error(self):
        update = FakeUpdate("Hallo!")
        manager = FakeManager()
        manager.send = lambda key, text: (_ for _ in ()).throw(ContextLimitError())
        await _on_update(update, FakeContext(), self.config, manager, None)
        self.assertIn("Kontext", update.effective_message.replies[-1][0])

    async def test_commands_do_not_call_the_model(self):
        update = FakeUpdate("/reset")
        manager = FakeManager()
        await _on_update(update, FakeContext(), self.config, manager, None)
        self.assertEqual(manager.calls, [])
        self.assertEqual(len(manager.resets), 1)
        self.assertIn("Neues Gespräch", update.effective_message.replies[-1][0])

    async def test_status_does_not_call_the_model(self):
        update = FakeUpdate("/status")
        manager = FakeManager()
        await _on_update(update, FakeContext(), self.config, manager, None)
        self.assertEqual(manager.calls, [])
        self.assertEqual(manager.status_calls, 1)
        self.assertIn("Kontextbudget", update.effective_message.replies[-1][0])

    async def test_voice_uses_same_chat_path_and_placeholder(self):
        update = FakeUpdate(voice=FakeMedia())
        manager = FakeManager(TurnResult("Kaffee notiert", False, 3, False), delay=1.2)
        stt = FakeStt(delay=0.1)
        await _on_update(update, FakeContext(), self.config, manager, stt)
        self.assertEqual(stt.calls[0], (b"test", ".ogg"))
        self.assertEqual(manager.calls[0][1], "Erinnere mich an den Kaffee.")
        self.assertEqual(update.effective_message.replies[0][0], "Einen Moment…")
        self.assertEqual(update.effective_message.replies[0][1].text, "Kaffee notiert")


if __name__ == "__main__":
    unittest.main()
