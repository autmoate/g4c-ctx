import unittest
from types import SimpleNamespace

from modules.context import ChatManager, ContextLimitError, SessionKey
from modules.gemma import Generation


class FakeConversation:
    def __init__(self, engine, system_prompt, messages):
        self.engine = engine
        self.system_prompt = system_prompt
        self.messages = list(messages)
        self.closed = False
        self.last_tokens = 0

    @property
    def token_count(self):
        return len(self.system_prompt.split()) + sum(
            len(item["content"].split()) for item in self.messages
        )

    def render_message_to_string(self, text):
        return "\n".join(
            [self.system_prompt]
            + [item["content"] for item in self.messages]
            + [text]
        )

    def get_benchmark_info(self):
        return SimpleNamespace(last_decode_token_count=self.last_tokens)

    def close(self):
        self.closed = True


class FakeEngine:
    def __init__(self, answers, truncated=False):
        self.answers = list(answers)
        self.truncated = truncated
        self.conversations = []
        self.create_calls = []
        self.send_calls = []

    def new_conversation(
        self,
        messages=None,
        *,
        system_prompt=None,
        max_output_tokens=None,
        constrained_json=False,
    ):
        self.create_calls.append(
            {
                "messages": list(messages or []),
                "system_prompt": system_prompt,
                "max_output_tokens": max_output_tokens,
                "constrained_json": constrained_json,
            }
        )
        conversation = FakeConversation(self, system_prompt or "", messages or [])
        self.conversations.append(conversation)
        return conversation

    def prompt_tokens(self, conversation, text):
        return len(text.split())

    def send(self, conversation, text, *, max_output_tokens=None, response_schema=None):
        self.send_calls.append(text)
        answer = self.answers.pop(0)
        conversation.last_tokens = len(answer.split())
        conversation.messages.append({"role": "user", "content": text})
        conversation.messages.append({"role": "assistant", "content": answer})
        return Generation(answer, conversation.last_tokens, self.truncated)

    def close_conversation(self, conversation):
        conversation.close()


PRIVATE = SessionKey(chat_id=1, user_id=1)
GROUP = SessionKey(chat_id=-1001, user_id=None)


class ChatManagerTests(unittest.TestCase):
    def manager(self, answers, *, context_tokens=100, output_tokens=2, max_sessions=32):
        self.engine = FakeEngine(answers)
        return ChatManager(
            self.engine,
            system_prompt="sys one two",
            context_tokens=context_tokens,
            output_tokens=output_tokens,
            max_sessions=max_sessions,
        )

    def test_system_prompt_and_native_history(self):
        manager = self.manager(["Antwort eins", "Antwort zwei"])
        first = manager.send(PRIVATE, "Hallo du")
        second = manager.send(PRIVATE, "Noch da")
        self.assertEqual(first.text, "Antwort eins")
        self.assertEqual(second.text, "Antwort zwei")
        self.assertEqual(self.engine.send_calls, ["Hallo du", "Noch da"])
        self.assertEqual(self.engine.create_calls[0]["system_prompt"], "sys one two")
        self.assertFalse(self.engine.create_calls[0]["constrained_json"])
        session = manager._sessions[PRIVATE]
        self.assertEqual(len(session.history), 4)
        self.assertEqual(
            session.history,
            [
                {"role": "user", "content": "Hallo du"},
                {"role": "assistant", "content": "Antwort eins"},
                {"role": "user", "content": "Noch da"},
                {"role": "assistant", "content": "Antwort zwei"},
            ],
        )

    def test_context_overflow_drops_oldest_complete_turns(self):
        manager = self.manager(["a b"] * 12, context_tokens=90)
        for index in range(6):
            result = manager.send(PRIVATE, f"Frage {index}")
        self.assertTrue(result.trimmed)
        session = manager._sessions[PRIVATE]
        self.assertEqual(len(session.history), 10)
        self.assertEqual(session.history[0], {"role": "user", "content": "Frage 1"})
        rebuilt = self.engine.create_calls[-1]["messages"]
        self.assertEqual(rebuilt, session.history[:-2])
        self.assertEqual(self.engine.send_calls[-1], "Frage 5")

    def test_context_limit_keeps_old_session_and_raises(self):
        manager = self.manager(["ok"], context_tokens=80)
        manager.send(PRIVATE, "Hallo")
        old = manager._sessions[PRIVATE].conversation
        with self.assertRaises(ContextLimitError):
            manager.send(PRIVATE, " ".join(["wort"] * 100))
        self.assertIs(manager._sessions[PRIVATE].conversation, old)
        self.assertFalse(old.closed)

    def test_private_and_group_are_isolated(self):
        manager = self.manager(["privat", "gruppe"])
        manager.send(PRIVATE, "Hallo privat")
        manager.send(GROUP, "Hallo Gruppe")
        self.assertIsNot(
            manager._sessions[PRIVATE].conversation,
            manager._sessions[GROUP].conversation,
        )
        self.assertEqual(manager._sessions[PRIVATE].history[0]["content"], "Hallo privat")
        self.assertEqual(manager._sessions[GROUP].history[0]["content"], "Hallo Gruppe")

    def test_speakers_are_only_added_to_group_model_input(self):
        manager = self.manager(["ok", "ok", "ok"])
        manager.send(GROUP, "Kaffee", speaker="Alex")
        manager.send(GROUP, "Tee", speaker="Alex B")
        manager.send(PRIVATE, "Milch", speaker="Alex")
        self.assertEqual(self.engine.send_calls, ["Alex: Kaffee", "Alex B: Tee", "Milch"])
        self.assertEqual(manager._sessions[GROUP].history[2]["content"], "Alex B: Tee")
        self.assertEqual(manager._sessions[PRIVATE].history[0]["content"], "Milch")

    def test_topics_are_separate_and_rebuild_preserves_speakers(self):
        first = SessionKey(GROUP.chat_id, None, 4)
        second = SessionKey(GROUP.chat_id, None, 8)
        manager = self.manager(["ok"] * 10, context_tokens=86)
        manager.send(second, "Anderes Thema", speaker="Sam")
        for index in range(8):
            result = manager.send(first, f"Frage {index}", speaker="Alex")
        self.assertTrue(result.trimmed)
        rebuilt = self.engine.create_calls[-1]["messages"]
        self.assertEqual(rebuilt, manager._sessions[first].history[:-2])
        self.assertTrue(rebuilt)
        self.assertTrue(all(m["content"].startswith("Alex: ") for m in rebuilt[::2]))
        manager.reset(first)
        self.assertEqual(manager._sessions[second].history[0]["content"], "Sam: Anderes Thema")

    def test_reset_closes_only_the_selected_session(self):
        manager = self.manager(["eins", "zwei", "drei"])
        manager.send(PRIVATE, "eins")
        manager.send(GROUP, "zwei")
        private = manager._sessions[PRIVATE].conversation
        group = manager._sessions[GROUP].conversation
        manager.reset(PRIVATE)
        self.assertTrue(private.closed)
        self.assertFalse(group.closed)
        manager.send(PRIVATE, "drei")
        self.assertIsNot(manager._sessions[PRIVATE].conversation, private)

    def test_session_limit_is_bounded(self):
        manager = self.manager(["a", "b", "c"], max_sessions=2)
        one = SessionKey(1, 1)
        two = SessionKey(2, 2)
        three = SessionKey(3, 3)
        manager.send(one, "a")
        manager.send(two, "b")
        first = manager._sessions[one].conversation
        manager.send(three, "c")
        self.assertTrue(first.closed)
        self.assertEqual(len(manager._sessions), 2)

    def test_status_reports_native_token_count_and_messages(self):
        manager = self.manager(["ok"])
        manager.send(PRIVATE, "Hallo du")
        tokens, messages = manager.status(PRIVATE)
        self.assertEqual(messages, 2)
        self.assertGreater(tokens, 0)
        self.assertEqual(tokens, manager._sessions[PRIVATE].conversation.token_count)


if __name__ == "__main__":
    unittest.main()
