import json
import unittest
from datetime import datetime
from zoneinfo import ZoneInfo

from modules.calendar_intent import (
    INTENT_SCHEMA,
    CalendarIntentManager,
    CalendarSession,
    _seed,
)
from modules.context import ContextLimitError, SessionKey
from tests.test_chat import FakeEngine


def payload(**overrides):
    value = {"aktion": "antworten"}
    value.update(overrides)
    return json.dumps(value, ensure_ascii=False)


def new_event(title, day, clock=None, end=None, owner=None):
    value = {"titel": title, "datum": day}
    if clock is not None:
        value["uhrzeit"] = clock
    if end is not None:
        value["bis"] = end
    if owner is not None:
        value["besitzer"] = owner
    return value


class CalendarIntentPromptTests(unittest.TestCase):
    def setUp(self):
        self.tz = ZoneInfo("Europe/Berlin")
        self.when = datetime(2026, 12, 26, 12, 27, tzinfo=self.tz)

    def test_seed_is_synthetic_and_relative(self):
        state = _seed(self.when.date())
        self.assertEqual(state.next_id, 5)
        self.assertEqual(
            [(event.id, event.title) for event in state.events],
            [(1, "Urlaub"), (2, "Besuch"), (3, "Beispieltermin"), (4, "Onlinebesprechung")],
        )
        self.assertEqual(state.events[0].end.isoformat(), "2027-01-02")

    def test_prompt_contains_state_sender_time_and_history(self):
        engine = FakeEngine([payload(antwort="Hallo.")])
        session = CalendarSession(engine, self.tz, "Europe/Berlin", 4096, 96)
        session.send("Hallo.", self.when, "Oli")
        prompt = engine.calls[0]
        self.assertIn("Zeitpunkt der Nachricht: Samstag, 26.12.2026, 12:27 Uhr", prompt)
        self.assertIn("Absender: Oli", prompt)
        self.assertIn("T1 | 23.12.2026–02.01.2027 | Urlaub | Anna", prompt)
        self.assertIn("Neue Nachricht: Hallo.", prompt)
        self.assertIn("Letzte Nachrichten:\n- keine", prompt)
        self.assertTrue(engine.conversations[0].constrained_json)
        self.assertIs(engine.response_schemas[0], INTENT_SCHEMA)
        self.assertNotIn("schreibwunsch", prompt)
        self.assertNotIn("quelle", prompt.lower())
        session.close()


class CalendarIntentFlowTests(unittest.TestCase):
    def setUp(self):
        self.tz = ZoneInfo("Europe/Berlin")
        self.when = datetime(2026, 12, 26, 12, 27, tzinfo=self.tz)

    def test_inserts_two_events_atomically_with_owner(self):
        engine = FakeEngine(
            [
                payload(
                    aktion="eintragen",
                    termine=[
                        new_event("Werkstatt", "2026-12-27", "10:00"),
                        new_event("Urlaub", "2027-01-03", end="2027-01-12"),
                    ],
                )
            ]
        )
        session = CalendarSession(engine, self.tz, "Europe/Berlin", 4096, 96)
        result = session.send("Trag beides ein.", self.when, "Oli")
        self.assertIn("Eingetragen", result.text)
        self.assertIn("Werkstatt", result.text)
        self.assertIn("Urlaub", result.text)
        events = session.state.appointments
        self.assertEqual(len(events), 6)
        self.assertEqual(events[-2].id, 5)
        self.assertEqual(events[-2].owner, "Oli")
        self.assertEqual(events[-1].id, 6)
        self.assertEqual(events[-1].end.isoformat(), "2027-01-12")
        self.assertEqual(session.message_count, 2)
        session.close()

    def test_change_and_later_display_use_the_same_state(self):
        engine = FakeEngine(
            [
                payload(aktion="eintragen", termine=[new_event("Werkstatt", "2026-12-27", "10:00")]),
                payload(aktion="aendern", aenderungen=[{"id": 5, "uhrzeit": "11:00"}]),
                payload(aktion="anzeigen", von="2026-12-27", bis="2026-12-27"),
            ]
        )
        session = CalendarSession(engine, self.tz, "Europe/Berlin", 4096, 96)
        session.send("Trag morgen um zehn Werkstatt ein.", self.when, "Oli")
        changed = session.send("Doch lieber um elf.", self.when, "Oli")
        self.assertIn("11:00 Uhr", changed.text)
        self.assertIn("Werkstatt", changed.text)
        display = session.send("Was steht morgen an?", self.when, "Oli")
        self.assertIn("Werkstatt", display.text)
        self.assertIn("11:00 Uhr", display.text)
        self.assertNotIn("10:00 Uhr", display.text)
        self.assertIn("T5", engine.calls[1])
        self.assertIn("T5", engine.calls[2])
        session.close()

    def test_cancel_removes_only_selected_event(self):
        engine = FakeEngine(
            [
                payload(
                    aktion="eintragen",
                    termine=[
                        new_event("Werkstatt", "2026-12-27", "10:00"),
                        new_event("Chor", "2026-12-28", "19:00"),
                    ],
                ),
                payload(aktion="absagen", ids=[6]),
            ]
        )
        session = CalendarSession(engine, self.tz, "Europe/Berlin", 4096, 96)
        session.send("Werkstatt und Chor.", self.when, "Oli")
        result = session.send("Chor fällt aus.", self.when, "Oli")
        self.assertIn("Abgesagt", result.text)
        self.assertEqual([event.title for event in session.state.appointments], ["Urlaub", "Besuch", "Beispieltermin", "Onlinebesprechung", "Werkstatt"])
        self.assertFalse(any(event.title == "Chor" for event in session.state.appointments))
        session.close()

    def test_display_includes_running_multiday_event(self):
        engine = FakeEngine([payload(aktion="anzeigen", von="2026-12-26", bis="2026-12-26")])
        session = CalendarSession(engine, self.tz, "Europe/Berlin", 4096, 96)
        result = session.send("Was steht heute an?", self.when, "Oli")
        self.assertIn("Urlaub", result.text)
        self.assertIn("23.12.2026–02.01.2027", result.text)
        session.close()

    def test_calendar_scopes_and_group_reset(self):
        manager = CalendarIntentManager(FakeEngine([]), self.tz, self.tz.key, 4096, 96)
        group = SessionKey(-1, None)
        private = SessionKey(1, 1)
        shared = manager.get(group)
        self.assertIs(shared, manager.get(group))
        self.assertIsNot(shared, manager.get(SessionKey(-2, None)))
        self.assertIsNot(shared, manager.get(private))
        shared._ensure_state(self.when)
        manager.get(private)._ensure_state(self.when)
        manager.reset(group)
        self.assertEqual(len(shared.state.appointments), 0)
        self.assertEqual(len(manager.get(private).state.appointments), 4)

    def test_oversize_turn_preserves_calendar_and_history(self):
        engine = FakeEngine([payload(antwort="Hallo.")])
        session = CalendarSession(engine, self.tz, self.tz.key, 4096, 320)
        session.send("Hallo", self.when, "User")
        before = (session.state.appointments, session.message_count)
        with self.assertRaises(ContextLimitError):
            session.send("X " * 5000, self.when, "User")
        self.assertEqual(before, (session.state.appointments, session.message_count))
        self.assertEqual(len(engine.calls), 1)

    def test_answer_changes_nothing(self):
        engine = FakeEngine([payload(aktion="antworten", antwort="Morgen ist frei.")])
        session = CalendarSession(engine, self.tz, "Europe/Berlin", 4096, 96)
        result = session.send("Ist morgen frei?", self.when, "Oli")
        self.assertEqual(result.text, "Morgen ist frei.")
        self.assertEqual(len(session.state.appointments), 4)
        session.close()

    def test_invalid_id_is_rejected_without_change(self):
        engine = FakeEngine(
            [payload(aktion="aendern", aenderungen=[{"id": 99, "uhrzeit": "11:00"}])]
        )
        session = CalendarSession(engine, self.tz, "Europe/Berlin", 4096, 96)
        result = session.send("Ändere den Termin.", self.when, "Oli")
        self.assertIn("nicht gefunden", result.text)
        self.assertEqual(len(session.state.appointments), 4)
        session.close()

    def test_implausible_year_is_rejected_without_change(self):
        engine = FakeEngine(
            [payload(aktion="eintragen", termine=[new_event("Silvester", "3120-12-31")])]
        )
        session = CalendarSession(engine, self.tz, "Europe/Berlin", 4096, 96)
        result = session.send("Am 31.12. ist Silvester.", self.when, "Oli")
        self.assertIn("außerhalb", result.text)
        self.assertEqual(len(session.state.appointments), 4)
        session.close()

    def test_invalid_model_output_changes_nothing(self):
        engine = FakeEngine(["kein json"])
        session = CalendarSession(engine, self.tz, "Europe/Berlin", 4096, 96)
        result = session.send("Hallo.", self.when, "Oli")
        self.assertIn("nicht verstanden", result.text)
        self.assertEqual(len(session.state.appointments), 4)
        session.close()

    def test_group_members_get_distinct_senders_and_owners(self):
        engine = FakeEngine(
            [
                payload(aktion="eintragen", termine=[new_event("Anna-Termin", "2026-12-27")]),
                payload(aktion="eintragen", termine=[new_event("Oli-Termin", "2026-12-28")]),
            ]
        )
        session = CalendarSession(engine, self.tz, "Europe/Berlin", 4096, 96)
        session.send("Trag Anna-Termin ein.", self.when, "Anna")
        session.send("Trag Oli-Termin ein.", self.when, "Oli")
        self.assertIn("Absender: Anna", engine.calls[0])
        self.assertIn("Absender: Oli", engine.calls[1])
        owners = [event.owner for event in session.state.appointments if event.id >= 5]
        self.assertEqual(owners, ["Anna", "Oli"])
        session.close()

    def test_list_all_includes_seed_and_distant_events(self):
        engine = FakeEngine([
            payload(aktion="eintragen", termine=[new_event("Probe", "1.5.2027")]),
            payload(aktion="anzeigen", alle=True),
        ])
        session = CalendarSession(engine, self.tz, self.tz.key, 4096, 320)
        session.send("Probe im Mai", self.when)
        result = session.send("Zeige alle Termine", self.when)
        self.assertIn("Alle Termine", result.text)
        self.assertEqual(result.text.count("• "), 5)
        self.assertIn("01.05.2027", result.text)
        self.assertIn("Urlaub", result.text)
        self.assertEqual(len(engine.calls), 2)

    def test_both_date_formats_correct_same_event(self):
        for day in ("31.12.2026", "2026-12-31"):
            with self.subTest(day=day):
                engine = FakeEngine([
                    payload(aktion="eintragen", termine=[new_event("Probe", "2027-01-01")]),
                    payload(aktion="aendern", aenderungen=[{"id": 5, "datum": day}]),
                ])
                session = CalendarSession(engine, self.tz, self.tz.key, 4096, 320)
                session.send("Probe", self.when)
                session.send("Verschieben", self.when)
                last = session.state.appointments[-1]
                self.assertEqual((last.id, last.start.isoformat()), (5, "2026-12-31"))

    def test_reject_ambiguous_or_incomplete_writes(self):
        for data in (
            payload(aktion="absagen", ids=[1], antwort="Wirklich?"),
            payload(aktion="absagen", ids=[True]),
            payload(aktion="aendern", aenderungen=[{"id": 2}]),
            payload(aktion="aendern", aenderungen=[{"id": 2, "uhrzeit": "12:00"}]),
            payload(aktion="eintragen", termine=[
                new_event("Erster", "1.1.2027"), new_event("Zweiter", "31.2.2027")]),
            payload(aktion="anzeigen", alle=True, von="1.1.2027", bis="2.1.2027"),
            payload(aktion="anzeigen"),
        ):
            with self.subTest(data=data):
                session = CalendarSession(FakeEngine([data]), self.tz, self.tz.key, 4096, 320)
                before = tuple(_seed(self.when.date()).events)
                result = session.send("Test", self.when)
                self.assertIn("Keine Änderung", result.text)
                self.assertEqual(session.state.appointments, before)

    def test_truncated_result_never_cancels(self):
        engine = FakeEngine([payload(aktion="absagen", ids=[2])], truncated=[True])
        session = CalendarSession(engine, self.tz, self.tz.key, 4096, 320)
        session.send("Test", self.when)
        self.assertEqual(len(session.state.appointments), 4)

    def test_reset_returns_to_seed(self):
        engine = FakeEngine(
            [
                payload(aktion="eintragen", termine=[new_event("Werkstatt", "2026-12-27")]),
                payload(aktion="anzeigen", von="2026-12-27", bis="2026-12-27"),
            ]
        )
        session = CalendarSession(engine, self.tz, "Europe/Berlin", 4096, 96)
        session.send("Werkstatt.", self.when, "Oli")
        self.assertEqual(len(session.state.appointments), 5)
        session.reset()
        self.assertEqual(session.message_count, 0)
        self.assertEqual(session.state.appointments, ())
        result = session.send("Was steht morgen an?", self.when, "Oli")
        self.assertIn("Urlaub", result.text)
        self.assertNotIn("Werkstatt", result.text)
        self.assertEqual(len(session.state.appointments), 4)
        session.close()


class BudgetEngine(FakeEngine):
    def new_conversation(self, messages=None, **kwargs):
        conversation = super().new_conversation(messages, **kwargs)
        conversation.token_count_override = 4000
        return conversation


class CalendarIntentBudgetTests(unittest.TestCase):
    def test_context_limit_is_checked_before_any_change(self):
        engine = BudgetEngine([payload(aktion="eintragen", termine=[new_event("Werkstatt", "2026-12-27")])])
        session = CalendarSession(
            engine,
            ZoneInfo("Europe/Berlin"),
            "Europe/Berlin",
            4096,
            96,
        )
        with self.assertRaises(ContextLimitError):
            session.send(
                "Trag morgen um zehn Werkstatt ein.",
                datetime(2026, 12, 26, 12, 27, tzinfo=ZoneInfo("Europe/Berlin")),
                "Oli",
            )
        self.assertEqual(session.message_count, 0)
        self.assertEqual(engine.calls, [])
        session.close()


class _CommandMessage:
    def __init__(self, text):
        self.text = text
        self.replies = []

    async def reply_text(self, text):
        self.replies.append(text)


class CalendarIntentCommandTests(unittest.IsolatedAsyncioTestCase):
    async def test_help_and_status_use_intent_texts(self):
        from types import SimpleNamespace
        from modules.telegram_bot import _handle_command

        engine = FakeEngine([])
        manager = CalendarIntentManager(
            engine,
            ZoneInfo("Europe/Berlin"),
            "Europe/Berlin",
            4096,
            96,
        )
        message = _CommandMessage("/help")
        update = SimpleNamespace(
            effective_message=message,
            effective_chat=SimpleNamespace(id=1, type="private"),
            effective_user=SimpleNamespace(id=1),
        )
        context = SimpleNamespace(bot=SimpleNamespace(username="helper"))
        config = SimpleNamespace(context_tokens=4096)
        await _handle_command(update, context, config, manager)
        self.assertIn("Kalender-Intent-Experiment", message.replies[0])
        message.text = "/status"
        await _handle_command(update, context, config, manager)
        self.assertIn("Intent-Experiment ·", message.replies[-1])
        self.assertIn("Kalender: 0 Termine", message.replies[-1])
        manager.close()


if __name__ == "__main__":
    unittest.main()
