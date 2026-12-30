import unittest
from types import SimpleNamespace

from modules.telegram_bot import (
    _command_for_me,
    _is_addressed,
    _is_allowed,
    _key as _key_for_test,
    _split_text,
    _status_text,
    _strip_mention,
)


def user(uid=11, is_bot=False, is_anonymous=False):
    return SimpleNamespace(
        id=uid, is_bot=is_bot, is_anonymous=is_anonymous, username="person"
    )


def chat(cid=11, kind="private"):
    return SimpleNamespace(id=cid, type=kind)


def message(text="", reply_to=None, thread_id=None, sender_chat=None):
    return SimpleNamespace(
        text=text,
        reply_to_message=reply_to,
        message_thread_id=thread_id,
        from_user=None,
        sender_chat=sender_chat,
    )


def update(text="", cid=11, kind="private", uid=11, reply_to=None, is_bot=False, sender_chat=None):
    return SimpleNamespace(
        effective_chat=chat(cid, kind),
        effective_user=user(uid, is_bot=is_bot),
        effective_message=message(text, reply_to, sender_chat=sender_chat),
    )


class AccessTests(unittest.TestCase):
    def setUp(self):
        self.cfg = SimpleNamespace(
            allowed_user_ids=frozenset({11, 12}),
            allowed_group_ids=frozenset({-1001}),
        )

    def test_private_allow_and_deny(self):
        self.assertTrue(_is_allowed(update(), self.cfg))
        self.assertFalse(_is_allowed(update(uid=99), self.cfg))

    def test_group_requires_both_user_and_group(self):
        self.assertTrue(_is_allowed(update(kind="group", cid=-1001), self.cfg))
        self.assertFalse(_is_allowed(update(kind="group", cid=-1002), self.cfg))
        self.assertFalse(_is_allowed(update(kind="group", cid=-1001, uid=99), self.cfg))

    def test_empty_group_list_blocks_groups(self):
        cfg = SimpleNamespace(allowed_user_ids=frozenset({11}), allowed_group_ids=frozenset())
        self.assertFalse(_is_allowed(update(kind="group", cid=-1001), cfg))

    def test_channel_bot_and_anonymous_are_rejected(self):
        self.assertFalse(_is_allowed(update(kind="channel", cid=-1001), self.cfg))
        self.assertFalse(_is_allowed(update(is_bot=True), self.cfg))
        self.assertFalse(_is_allowed(update(sender_chat=SimpleNamespace(id=-1001)), self.cfg))
        anonymous = update()
        anonymous.effective_user.is_anonymous = True
        self.assertFalse(_is_allowed(anonymous, self.cfg))

    def test_group_addressing(self):
        self.assertTrue(_is_addressed(update(), 5, "helper"))
        self.assertFalse(_is_addressed(update("Hallo", kind="group", cid=-1001), 5, "helper"))
        self.assertTrue(_is_addressed(update("@helper was steht an?", kind="group", cid=-1001), 5, "helper"))
        self.assertFalse(_is_addressed(update("/status", kind="group", cid=-1001), 5, "helper"))
        self.assertTrue(_is_addressed(update("/status@helper", kind="group", cid=-1001), 5, "helper"))
        self.assertFalse(_is_addressed(update("/status@other", kind="group", cid=-1001), 5, "helper"))
        reply = SimpleNamespace(from_user=SimpleNamespace(id=5))
        self.assertTrue(_is_addressed(update(kind="group", cid=-1001, reply_to=reply), 5, "helper"))

    def test_mention_strip_and_chunking(self):
        self.assertEqual(_strip_mention("@helper Termin", "helper"), "Termin")
        chunks = _split_text("a" * 50, limit=20)
        self.assertTrue(all(len(chunk) <= 20 for chunk in chunks))
        self.assertEqual("".join(chunks), "a" * 50)

    def test_group_and_private_session_keys(self):
        private = _key_for_test(update())
        group = _key_for_test(update(kind="group", cid=-1001))
        self.assertEqual((private.kind, private.scope_id), ("user", 11))
        self.assertEqual((group.kind, group.scope_id), ("group", -1001))

    def test_commands_for_another_bot_are_ignored(self):
        self.assertEqual(_command_for_me("/status", "helper"), "/status")
        self.assertEqual(_command_for_me("/status@helper", "helper"), "/status")
        self.assertIsNone(_command_for_me("/status@other", "helper"))

    def test_status_text_has_no_calendar(self):
        value = _status_text(4, 100, 4096)
        self.assertIn("Kontextbudget", value)
        self.assertIn("Verlauf: 4 Nachrichten", value)
        self.assertNotIn("Kalender", value)


if __name__ == "__main__":
    unittest.main()
