import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from modules.gemma import Generation
from modules.timer_intent import TimerIntent

TZ = ZoneInfo("Europe/Berlin")
NOW = datetime(2026, 12, 28, 14, 30, tzinfo=timezone.utc)


class FakeConversation:
    def __init__(self, prompt_tokens=10):
        self.prompt_tokens = prompt_tokens
        self.closed = False

    @property
    def token_count(self):
        return self.prompt_tokens

    def close(self):
        self.closed = True


class FakeEngine:
    def __init__(self, text, *, truncated=False, prompt_tokens=10):
        self.text = text
        self.truncated = truncated
        self.prompt_tokens_value = prompt_tokens
        self.conversation = None
        self.sent = None

    def new_conversation(self, **kwargs):
        self.conversation = FakeConversation(self.prompt_tokens_value)
        self.conversation.kwargs = kwargs
        return self.conversation

    def prompt_tokens(self, conversation, text):
        return 5

    def send(self, conversation, text, *, response_schema=None):
        self.sent = (text, response_schema)
        return Generation(self.text, 4, self.truncated)

    def close_conversation(self, conversation):
        conversation.close()


class TimerIntentTests(unittest.TestCase):
    def intent(self, text, **kwargs):
        engine = FakeEngine(text, **kwargs)
        return TimerIntent(engine, TZ, 4096, 96), engine

    def test_duration_is_relative_to_now(self):
        intent, engine = self.intent('{"typ":"dauer","wert":"15"}')
        result = intent.suggest("in 15 Minuten", NOW)
        self.assertEqual(result.status, "ok")
        self.assertEqual(result.due_at.isoformat(), "2026-12-28T14:45:00+00:00")
        self.assertEqual(engine.sent[0], "in 15 Minuten")

    def test_day_and_weekday(self):
        intent, _ = self.intent('{"typ":"tag","wert":"1 09:00"}')
        self.assertEqual(
            intent.suggest("morgen um neun", NOW).due_at.isoformat(),
            "2026-12-29T08:00:00+00:00",
        )
        intent, _ = self.intent('{"typ":"wochentag","wert":"5 18:00"}')
        self.assertEqual(
            intent.suggest("Freitag um sechs", NOW).due_at.isoformat(),
            "2027-01-01T17:00:00+00:00",
        )

    def test_date_without_year_rolls_to_next_year_when_past(self):
        intent, _ = self.intent('{"typ":"datum","wert":"28.12. 09:00"}')
        self.assertEqual(
            intent.suggest("28.12. um neun", NOW).due_at.isoformat(),
            "2027-12-28T08:00:00+00:00",
        )

    def test_open_and_invalid_are_not_scheduled(self):
        intent, _ = self.intent('{"typ":"offen","wert":""}')
        result = intent.suggest("irgendwann", NOW)
        self.assertEqual(result.status, "open")
        self.assertIsNone(result.due_at)

        intent, _ = self.intent('{"typ":"dauer","wert":"morgen"}')
        result = intent.suggest("morgen", NOW)
        self.assertEqual(result.status, "invalid")
        self.assertIsNone(result.due_at)

    def test_truncated_and_broken_json_are_invalid(self):
        intent, _ = self.intent('{"typ":"dauer"', truncated=True)
        result = intent.suggest("in 15 Minuten", NOW)
        self.assertEqual(result.status, "invalid")
        self.assertIsNone(result.due_at)

        intent, _ = self.intent("kein json")
        result = intent.suggest("in 15 Minuten", NOW)
        self.assertEqual(result.status, "invalid")

    def test_context_limit_is_reported_without_generation(self):
        engine = FakeEngine('{"typ":"offen","wert":""}', prompt_tokens=4096)
        intent = TimerIntent(engine, TZ, 4096, 96)
        result = intent.suggest("Text", NOW)
        self.assertEqual(result.status, "error")
        self.assertIsNone(engine.sent)


if __name__ == "__main__":
    unittest.main()
