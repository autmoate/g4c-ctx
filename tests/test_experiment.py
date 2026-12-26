import unittest
from datetime import datetime
from zoneinfo import ZoneInfo

from modules.context import ContextLimitError, SessionKey
from modules.experiment import (
    ExperimentManager,
    ExperimentSession,
    _calendar_lines,
    _system_prompt,
    _time_context,
)
from tests.test_chat import FakeEngine


class ExperimentPromptTests(unittest.TestCase):
    def setUp(self):
        self.tz = ZoneInfo("Europe/Berlin")
        self.when = datetime(2026, 12, 26, 12, 27, tzinfo=self.tz)

    def test_calendar_seed_is_synthetic_and_relative(self):
        lines = _calendar_lines(self.when.date())
        self.assertEqual(lines[0], "23.12.2026–02.01.2027 | Urlaub")
        self.assertEqual(lines[1], "28.12.2026 12:00 | Besuch")
        self.assertEqual(lines[2], "04.01.2027 09:00 | Beispieltermin")
        self.assertEqual(lines[3], "05.01.2027 12:00 | Onlinebesprechung")

    def test_time_context_names_today_tomorrow_and_overmorrow(self):
        text = _time_context(self.when, "Europe/Berlin")
        self.assertIn("Aktuelle Ortszeit: Samstag, 26.12.2026, 12:27 Uhr", text)
        self.assertIn("Heute: Samstag, 26.12.2026", text)
        self.assertIn("Morgen: Sonntag, 27.12.2026", text)
        self.assertIn("Übermorgen: Montag, 28.12.2026", text)
        self.assertIn("Zeitzone: Europe/Berlin", text)

    def test_system_prompt_is_natural_and_has_no_old_contract(self):
        text = _system_prompt(self.when, "Europe/Berlin")
        self.assertIn("Du bist mein persönlicher Kalenderassistent", text)
        self.assertIn("nichts dauerhaft gespeichert", text)
        self.assertIn("Kalender (synthetischer Ausgangsstand)", text)
        self.assertIn("23.12.2026–02.01.2027 | Urlaub", text)
        self.assertNotIn("schreibwunsch", text)
        self.assertNotIn("zeitraum", text)
        self.assertNotIn("JSON", text)
        self.assertNotIn("Quelle", text)


class ExperimentSessionTests(unittest.TestCase):
    def setUp(self):
        self.tz = ZoneInfo("Europe/Berlin")
        self.when = datetime(2026, 12, 26, 12, 27, tzinfo=self.tz)

    def test_send_uses_one_unstructured_model_turn(self):
        engine = FakeEngine(["**Klar**, ich merke mir beides."])
        session = ExperimentSession(engine, self.tz, "Europe/Berlin", 4096, 96)
        result = session.send("Trag den 6.1. und 8. bis 10.1. ein.", self.when)
        self.assertEqual(result.text, "Klar, ich merke mir beides.")
        self.assertEqual(len(engine.calls), 1)
        self.assertIsNone(engine.response_schemas[0])
        self.assertFalse(engine.conversations[0].constrained_json)
        self.assertIn("Heute: Samstag, 26.12.2026", engine.calls[0])
        self.assertIn("Trag den 6.1.", engine.calls[0])
        self.assertIn("Kalender (synthetischer Ausgangsstand)", engine.conversations[0].system_prompt)
        self.assertEqual(session.pending_count, 0)
        self.assertIsNone(session.summary_status)
        self.assertEqual(len(session.state.appointments), 4)
        session.close()

    def test_correction_stays_in_the_same_conversation(self):
        engine = FakeEngine(
            [
                "Ich merke mir den 6.1. für Oma.",
                "Dann ist der Aufenthalt vom 8. bis 10.1. vorgemerkt.",
            ]
        )
        session = ExperimentSession(engine, self.tz, "Europe/Berlin", 4096, 96)
        session.send("Am 6.1. ist das Kind bei Oma.", self.when)
        session.send("Korrektur: Der Aufenthalt geht vom 8. bis 10.1.", self.when)
        self.assertEqual(len(engine.calls), 2)
        history = engine.conversations[0].messages
        self.assertIn("Am 6.1. ist das Kind bei Oma.", history[0]["content"])
        self.assertIn("Dann ist der Aufenthalt", history[3]["content"])
        self.assertEqual(session.message_count, 4)
        self.assertEqual(engine.response_schemas, [None, None])
        session.close()

    def test_context_budget_includes_used_context(self):
        engine = FakeEngine(["Erste Antwort.", "Zweite Antwort."])
        session = ExperimentSession(engine, self.tz, "Europe/Berlin", 4096, 96)
        session.send("Erste Nachricht.", self.when)
        engine.conversations[0].token_count_override = 4000
        result = session.send("Kurze Nachricht.", self.when)
        self.assertTrue(result.trimmed)
        self.assertEqual(session.message_count, 2)
        self.assertIn("Kurze Nachricht.", engine.calls[1])
        session.close()

    def test_rejected_oversized_message_keeps_history(self):
        engine = FakeEngine(["Antwort."])
        session = ExperimentSession(engine, self.tz, "Europe/Berlin", 4096, 96)
        session.send("Bisherige Nachricht.", self.when)
        before = list(session._history)
        with self.assertRaises(ContextLimitError):
            session.send("wort " * 5000, self.when)
        self.assertEqual(session._history, before)
        self.assertEqual(session.message_count, 2)
        session.close()

    def test_reset_rebuilds_without_any_persisted_state(self):
        engine = FakeEngine(
            ["Antwort eins.", "Antwort zwei nach Reset."]
        )
        session = ExperimentSession(engine, self.tz, "Europe/Berlin", 4096, 96)
        session.send("Erste Nachricht.", self.when)
        first = engine.conversations[0]
        session.reset()
        self.assertTrue(first.closed)
        self.assertEqual(session.message_count, 0)
        self.assertEqual(session.token_count, 0)
        session.send("Neue Nachricht.", self.when)
        self.assertEqual(len(engine.conversations), 2)
        self.assertEqual(session.message_count, 2)
        session.close()

    def test_separate_chats_have_separate_histories(self):
        engine = FakeEngine(["A", "B"])
        manager = ExperimentManager(
            engine, self.tz, "Europe/Berlin", 4096, 96
        )
        left = manager.get(SessionKey(chat_id=1, user_id=1))
        right = manager.get(SessionKey(chat_id=2, user_id=2))
        left.send("Links.", self.when)
        right.send("Rechts.", self.when)
        self.assertIsNot(left, right)
        self.assertEqual(left.message_count, 2)
        self.assertEqual(right.message_count, 2)
        self.assertNotIn("Links.", engine.calls[1])
        manager.close()


if __name__ == "__main__":
    unittest.main()


class _FakeCommandMessage:
    def __init__(self, text):
        self.text = text
        self.replies = []

    async def reply_text(self, text):
        self.replies.append(text)


class ExperimentCommandTests(unittest.IsolatedAsyncioTestCase):
    async def test_summary_is_disabled_without_model_call(self):
        from types import SimpleNamespace
        from modules.telegram_bot import _handle_command

        engine = FakeEngine([])
        manager = ExperimentManager(
            engine,
            ZoneInfo("Europe/Berlin"),
            "Europe/Berlin",
            4096,
            96,
        )
        message = _FakeCommandMessage("/summary")
        update = SimpleNamespace(
            effective_message=message,
            effective_chat=SimpleNamespace(id=1, type="private"),
            effective_user=SimpleNamespace(id=1),
        )
        context = SimpleNamespace(bot=SimpleNamespace(username="helper"))
        config = SimpleNamespace(context_tokens=4096)
        await _handle_command(update, context, config, manager, "Test")
        self.assertEqual(len(message.replies), 1)
        self.assertIn("keine Summary", message.replies[0])
        self.assertEqual(engine.calls, [])
        manager.close()

    async def test_status_reports_synthetic_calendar(self):
        from types import SimpleNamespace
        from modules.telegram_bot import _handle_command

        engine = FakeEngine([])
        manager = ExperimentManager(
            engine,
            ZoneInfo("Europe/Berlin"),
            "Europe/Berlin",
            4096,
            96,
        )
        message = _FakeCommandMessage("/status")
        update = SimpleNamespace(
            effective_message=message,
            effective_chat=SimpleNamespace(id=1, type="private"),
            effective_user=SimpleNamespace(id=1),
        )
        context = SimpleNamespace(bot=SimpleNamespace(username="helper"))
        config = SimpleNamespace(context_tokens=4096)
        await _handle_command(update, context, config, manager, "Test")
        self.assertEqual(len(message.replies), 1)
        self.assertIn("Experiment ·", message.replies[0])
        self.assertIn("Kalender: 4 Termine", message.replies[0])
        self.assertEqual(engine.calls, [])
        manager.close()
