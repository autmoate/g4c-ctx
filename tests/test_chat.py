import json
import tempfile
import unittest
from datetime import date, datetime, time
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from modules.context import ChatManager, ChatSession, SessionKey
from modules.formatting import plain_telegram_text
from modules.storage import StateStore
from modules.summary import Appointment, SummaryState
from modules.telegram_bot import _key as _key_for_test
from modules.telegram_bot import (
    _command_for_me,
    _is_addressed,
    _is_allowed,
    _split_text,
    _strip_mention,
)


def chat_payload(answer="", period=None, write=False):
    return json.dumps(
        {
            "antwort": answer,
            "zeitraum": period or "keine",
            "schreibwunsch": write,
        }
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


def update(
    text="", cid=11, kind="private", uid=11, reply_to=None, is_bot=False,
    sender_chat=None,
):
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
        self.assertFalse(
            _is_allowed(update(kind="group", cid=-1001, uid=99), self.cfg)
        )

    def test_empty_group_list_blocks_groups(self):
        cfg = SimpleNamespace(
            allowed_user_ids=frozenset({11}), allowed_group_ids=frozenset()
        )
        self.assertFalse(_is_allowed(update(kind="group", cid=-1001), cfg))

    def test_channel_bot_and_anonymous_are_rejected(self):
        self.assertFalse(_is_allowed(update(kind="channel", cid=-1001), self.cfg))
        self.assertFalse(_is_allowed(update(is_bot=True), self.cfg))
        self.assertFalse(
            _is_allowed(
                update(sender_chat=SimpleNamespace(id=-1001)), self.cfg
            )
        )
        anonymous = update()
        anonymous.effective_user.is_anonymous = True
        self.assertFalse(_is_allowed(anonymous, self.cfg))

    def test_group_addressing(self):
        self.assertTrue(_is_addressed(update(), 5, "helper"))
        self.assertFalse(
            _is_addressed(update("Hallo", kind="group", cid=-1001), 5, "helper")
        )
        self.assertTrue(
            _is_addressed(
                update("@helper was steht an?", kind="group", cid=-1001),
                5,
                "helper",
            )
        )
        self.assertTrue(
            _is_addressed(
                update("/status", kind="group", cid=-1001), 5, "helper"
            )
        )
        reply = SimpleNamespace(from_user=SimpleNamespace(id=5))
        self.assertTrue(
            _is_addressed(
                update(kind="group", cid=-1001, reply_to=reply), 5, "helper"
            )
        )

    def test_mention_strip_and_chunking(self):
        self.assertEqual(_strip_mention("@helper Termin", "helper"), "Termin")
        self.assertEqual(
            _strip_mention("@helper Fällt der Termin aus?", "helper"),
            "Fällt der Termin aus?",
        )
        chunks = _split_text("a" * 50, limit=20)
        self.assertTrue(all(len(chunk) <= 20 for chunk in chunks))
        self.assertEqual("".join(chunks), "a" * 50)

    def test_group_and_private_session_keys(self):
        private = _key_for_test(update())
        group = _key_for_test(update(kind="group", cid=-1001))
        self.assertEqual((private.kind, private.scope_id), ("user", 11))
        self.assertEqual((group.kind, group.scope_id), ("group", -1001))

    def test_plain_telegram_text_removes_markdown_and_refs(self):
        raw = (
            "Hier sind deine Termine:\n\n"
            "*   **05.01.2027:**\n"
            "    *   15:30 Uhr: Arzt (Termin T3)\n"
            "    *   19:00 Uhr: Chorprobe (Termin T2)\n"
            "*   **06.01.2027:**\n"
            "    *   Messe (bis 07.01.2027) (Termin T4)\n"
        )
        expected = (
            "Hier sind deine Termine:\n\n"
            "05.01.2027\n"
            "• 15:30 Uhr: Arzt\n"
            "• 19:00 Uhr: Chorprobe\n"
            "06.01.2027\n"
            "• Messe (bis 07.01.2027)"
        )
        self.assertEqual(plain_telegram_text(raw), expected)

    def test_commands_for_another_bot_are_ignored(self):
        self.assertEqual(_command_for_me("/status", "helper"), "/status")
        self.assertEqual(
            _command_for_me("/status@helper", "helper"), "/status"
        )
        self.assertIsNone(_command_for_me("/status@other", "helper"))


class FakeInfo:
    last_decode_token_count = 3


class FakeResponse:
    def __init__(self, text):
        self.text = text
        self.contents = None


class FakeConversation:
    def __init__(self, engine, seed):
        self.engine = engine
        self.messages = list(seed)
        self.closed = False
        self.token_count_override = None

    @property
    def token_count(self):
        if self.token_count_override is not None:
            return self.token_count_override
        return sum(len(item["content"].split()) for item in self.messages)

    def render_message_to_string(self, text):
        parts = [item["content"] for item in self.messages]
        return "\n".join(parts + [text])

    def send_message(self, text, **kwargs):
        self.messages.append({"role": "user", "content": text})
        answer = self.engine.answers.pop(0)
        self.messages.append({"role": "assistant", "content": answer})
        return FakeResponse(answer)

    def get_benchmark_info(self):
        return FakeInfo()

    def close(self):
        self.closed = True


class FakeEngine:
    def __init__(self, answers, truncated=None):
        self.answers = list(answers)
        self.truncated = list(truncated or [])
        self.conversations = []
        self.calls = []
        self.response_schemas = []

    def new_conversation(
        self,
        messages=None,
        *,
        system_prompt=None,
        max_output_tokens=None,
        constrained_json=False,
    ):
        conversation = FakeConversation(self, messages or [])
        conversation.system_prompt = system_prompt
        conversation.max_output_tokens = max_output_tokens
        conversation.constrained_json = constrained_json
        self.conversations.append(conversation)
        return conversation

    def prompt_tokens(self, conversation, text):
        return len(conversation.render_message_to_string(text).split())

    def close_conversation(self, conversation):
        conversation.close()

    def send(
        self, conversation, text, *, max_output_tokens=None, response_schema=None
    ):
        from modules.gemma import Generation

        self.calls.append(text)
        self.response_schemas.append(response_schema)
        response = conversation.send_message(text)
        truncated = self.truncated.pop(0) if self.truncated else False
        return Generation(response.text, 640 if truncated else 3, truncated)


class ContextTests(unittest.TestCase):
    def setUp(self):
        self.tz = ZoneInfo("Europe/Berlin")
        self.when = datetime(2026, 12, 20, 23, 58, tzinfo=self.tz)

    def test_assistant_answer_is_cleaned(self):
        engine = FakeEngine(["**Antwort** mit T1 (Termin T1)."])
        session = ChatSession(engine, self.tz, 4096, 320)
        result = session.send("Frage", self.when)
        self.assertEqual(result.text, "Antwort mit.")
        self.assertEqual(session._history[-1]["content"], "Antwort mit.")
        session.close()


    def test_period_list_is_deterministic_and_excludes_other_weeks(self):
        now = datetime(2026, 12, 25, 12, 0, tzinfo=self.tz)
        state = SummaryState(
            appointments=(
                Appointment("T1", "Arzt", date(2026, 12, 22), time(9, 0), 1, "Alice"),
                Appointment("T2", "Chor", date(2026, 12, 23), time(19, 0), 1, "Alice"),
                Appointment("T3", "Museum", date(2027, 1, 4), time(10, 0), 1, "Alice"),
                Appointment("T4", "Alt", date(2026, 12, 15), time(10, 0), 1, "Alice"),
                Appointment("T5", "Feiertag", date(2026, 12, 25), None, 1, "Alice"),
            ),
            next_ref=6,
            version=1,
        )
        with tempfile.TemporaryDirectory() as tmp:
            store = StateStore(tmp)
            store.save("user", 11, state, title="Kalender", when=now)
            engine = FakeEngine(
                [
                    chat_payload(period="diese_woche"),
                    chat_payload(period="letzte_woche"),
                ]
            )
            session = ChatSession(
                engine,
                self.tz,
                4096,
                96,
                key=SessionKey(1, 11),
                store=store,
            )
            result = session.send(
                "Zeigst du mir mal die Termine für diese Woche?", now
            )
            self.assertEqual(len(engine.calls), 1)
            self.assertIn("Arzt", result.text)
            self.assertIn("Chor", result.text)
            self.assertIn("Feiertag", result.text)
            self.assertIn("Ganztägig", result.text)
            self.assertNotIn("Museum", result.text)
            self.assertNotIn("Alt", result.text)
            self.assertNotIn("T1", result.text)
            self.assertNotIn("*", result.text)
            past = session.send(
                "Zeigst du mir die Termine von letzter Woche?", now
            )
            self.assertIn("Alt", past.text)
            self.assertNotIn("Arzt", past.text)
            session.close()

    def test_model_context_omits_past_appointments(self):
        now = datetime(2026, 12, 25, 12, 0, tzinfo=self.tz)
        state = SummaryState(
            appointments=(
                Appointment("T1", "Alt", date(2026, 12, 15), time(9, 0), 1, "Alice"),
                Appointment("T2", "Neu", date(2026, 12, 26), time(9, 0), 1, "Alice"),
            ),
            next_ref=3,
            version=1,
        )
        with tempfile.TemporaryDirectory() as tmp:
            store = StateStore(tmp)
            store.save("user", 11, state, title="Kalender", when=now)
            engine = FakeEngine(["Antwort"])
            session = ChatSession(
                engine,
                self.tz,
                4096,
                96,
                key=SessionKey(1, 11),
                store=store,
            )
            session.send("Was ist mit dem Arzt?", now)
            prompt = engine.calls[0]
            self.assertIn("Neu", prompt)
            self.assertNotIn("Alt", prompt)
            session.close()


    def test_write_request_is_not_swallowed_by_list_logic(self):
        now = datetime(2026, 12, 25, 12, 0, tzinfo=self.tz)
        engine = FakeEngine([chat_payload("Vorgemerkt.", write=True)])
        session = ChatSession(engine, self.tz, 4096, 96)
        result = session.send(
            "Trag morgen um zehn einen Termin beim Zahnarzt ein.", now
        )
        self.assertEqual(result.text, "Vorgemerkt.")
        self.assertEqual(len(engine.calls), 1)
        self.assertEqual(session.pending_count, 1)
        self.assertTrue(session._pending[0].calendar_request)
        session.close()

    def test_period_list_hint_uses_singular_for_one_pending_turn(self):
        now = datetime(2026, 12, 25, 12, 0, tzinfo=self.tz)
        engine = FakeEngine(
            ["Antwort", chat_payload(period="diese_woche")]
        )
        session = ChatSession(engine, self.tz, 4096, 96)
        session.send("Werkstatt morgen.", now)
        result = session.send(
            "Zeigst du mir die Termine für diese Woche?", now
        )
        self.assertIn(
            "1 neuer Beitrag ist noch nicht zusammengefasst", result.text
        )
        self.assertNotIn("1 neue Beiträge", result.text)
        session.close()


    def test_manager_passes_auto_summary_ratio(self):
        manager = ChatManager(
            FakeEngine([]),
            self.tz,
            4096,
            96,
            auto_summary_ratio=0.50,
        )
        session = manager.get(SessionKey(1, 11))
        self.assertEqual(session.auto_summary_tokens, 2048)
        manager.close()


    def test_conversation_recreated_constrained_after_summary_and_reset(self):
        engine = FakeEngine(
            [
                chat_payload("Antwort", write=True),
                json.dumps(
                    {
                        "aenderungen": [
                            {
                                "vorgang": "neu",
                                "quelle": 1,
                                "titel": "Werkstatt",
                                "datum": "2026-12-21",
                            }
                        ],
                    }
                ),
            ]
        )
        session = ChatSession(engine, self.tz, 4096, 96)
        session.send("Werkstatt morgen.", self.when)
        session.summary_commit(self.when)
        self.assertTrue(engine.conversations[-1].constrained_json)
        session.reset()
        self.assertTrue(engine.conversations[-1].constrained_json)
        session.close()

    def test_roles_include_previous_assistant_turn(self):
        engine = FakeEngine(["Erste Antwort", "Zweite Antwort"])
        session = ChatSession(engine, self.tz, 4096, 320)
        session.send("Erste Frage", self.when)
        session.send("Zweite Frage", self.when)
        self.assertEqual(
            session.roles, ["user", "assistant", "user", "assistant"]
        )
        last = engine.conversations[-1].messages
        self.assertEqual(last[-3]["role"], "assistant")
        self.assertIn("Erste Antwort", last[-3]["content"])

    def test_two_chats_share_engine_without_mixing(self):
        engine = FakeEngine(["A", "B"])
        manager = ChatManager(engine, self.tz, 4096, 320)
        one = manager.get(SessionKey(1, 11))
        two = manager.get(SessionKey(2, 12))
        one.send("Chat eins", self.when)
        two.send("Chat zwei", self.when)
        self.assertEqual(one.roles, ["user", "assistant"])
        self.assertEqual(two.roles, ["user", "assistant"])
        self.assertNotEqual(engine.conversations[0].messages, engine.conversations[1].messages)

    def test_reset_rebuilds_empty_context(self):
        engine = FakeEngine(["Antwort"])
        session = ChatSession(engine, self.tz, 4096, 320)
        session.send("Frage", self.when)
        session.reset()
        self.assertEqual(session.roles, [])
        self.assertEqual(engine.conversations[-1].messages, [])

    def test_context_trimming_is_visible(self):
        engine = FakeEngine(["Antwort eins", "Antwort zwei"])
        session = ChatSession(engine, self.tz, 35, 2, 1.0)
        session.send("eins zwei drei", self.when)
        result = session.send("vier fünf sechs", self.when)
        self.assertTrue(result.trimmed)
        self.assertEqual(session.roles, ["user", "assistant"])


if __name__ == "__main__":
    unittest.main()
