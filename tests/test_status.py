import unittest

from modules.telegram_bot import _deliver_result, _status_text


class FakeMessage:
    def __init__(self):
        self.replies = []

    async def reply_text(self, text):
        self.replies.append(text)


class FakeStatus:
    def __init__(self):
        self.edits = []
        self.deleted = False

    async def edit_text(self, text):
        self.edits.append(text)

    async def delete(self):
        self.deleted = True


class StatusTests(unittest.IsolatedAsyncioTestCase):
    def test_compact_status_uses_real_token_count(self):
        self.assertEqual(
            _status_text(4, 2, 5, 1250, 4096, "ausstehend"),
            "Kontext: 1.250/4.096 Token (31 %) · "
            "Verlauf: 4 Nachrichten, 2 offen · Kalender: 5 Termine · "
            "Auto-Summary: ausstehend",
        )

    def test_status_omits_summary_without_pending(self):
        self.assertEqual(
            _status_text(4, 0, 5, 1250, 4096),
            "Kontext: 1.250/4.096 Token (31 %) · "
            "Verlauf: 4 Nachrichten, 0 offen · Kalender: 5 Termine",
        )

    async def test_status_is_replaced_by_answer(self):
        message = FakeMessage()
        status = FakeStatus()
        await _deliver_result(message, "Kurze Antwort.", status)
        self.assertEqual(status.edits, ["Kurze Antwort."])
        self.assertEqual(message.replies, [])

    async def test_status_first_chunk_and_rest(self):
        message = FakeMessage()
        status = FakeStatus()
        await _deliver_result(message, "a" * 3600, status)
        self.assertEqual(status.edits, ["a" * 3500])
        self.assertEqual(message.replies, ["a" * 100])

    async def test_no_status_uses_normal_replies(self):
        message = FakeMessage()
        await _deliver_result(message, "Hallo", None)
        self.assertEqual(message.replies, ["Hallo"])


if __name__ == "__main__":
    unittest.main()
