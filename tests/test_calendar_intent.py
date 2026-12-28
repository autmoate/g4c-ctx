import json
import tempfile
import unittest
from datetime import date, datetime, time, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from zoneinfo import ZoneInfo

from modules.calendar_intent import (
    INTENT_SCHEMA,
    SYSTEM_PROMPT,
    CalendarIntentManager,
    CalendarSession,
)
from modules.calendar_store import (
    CalendarDraft,
    CalendarEvent,
    CalendarStore,
    StoreError,
    scope_for,
)
from modules.context import ContextLimitError, SessionKey
from tests.test_chat import FakeEngine

TZ = ZoneInfo("Europe/Berlin")
WHEN = datetime(2026, 12, 26, 12, 27, tzinfo=TZ)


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


def add_seed(store: CalendarStore, key: SessionKey) -> None:
    today = WHEN.date()
    store.insert_many(
        scope_for(key),
        [
            CalendarDraft("Urlaub", today - timedelta(days=3), today + timedelta(days=7), None, "Anna"),
            CalendarDraft("Besuch", today + timedelta(days=2), None, time(12, 0), "Oli"),
            CalendarDraft("Beispieltermin", today + timedelta(days=9), None, time(9, 0), "Anna"),
            CalendarDraft("Onlinebesprechung", today + timedelta(days=10), None, time(12, 0), "Oli"),
        ],
    )


class _Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = CalendarStore(Path(self.tmp.name) / "calendar.sqlite3")
        self.key = SessionKey(1, 1)

    def tearDown(self):
        self.tmp.cleanup()

    def session(self, engine, *, context=4096, output=96, key=None):
        return CalendarSession(
            engine, TZ, "Europe/Berlin", context, output, self.store, key or self.key
        )


class CalendarIntentPromptTests(_Base):
    def test_new_scope_has_no_synthetic_events(self):
        engine = FakeEngine([payload(antwort="Hallo.")])
        session = self.session(engine)
        session.send("Hallo.", WHEN, "Oli")
        prompt = engine.calls[0]
        self.assertIn("Aktueller Kalender:\n- keine", prompt)
        self.assertIn("Absender: Oli", prompt)
        self.assertIn("Zeitpunkt der Nachricht: Samstag, 26.12.2026, 12:27 Uhr", prompt)
        self.assertIn("Neue Nachricht: Hallo.", prompt)
        self.assertTrue(engine.conversations[0].constrained_json)
        self.assertIs(engine.response_schemas[0], INTENT_SCHEMA)
        self.assertNotIn("schreibwunsch", prompt)
        self.assertNotIn("quelle", prompt.lower())
        session.close()

    def test_prompt_contains_store_event_sender_and_history(self):
        engine = FakeEngine([payload(antwort="Hallo."), payload(antwort="Noch da.")])
        session = self.session(engine)
        self.store.insert_many(
            scope_for(self.key),
            [CalendarDraft("Werkstatt", date(2026, 12, 27), None, time(10, 0), "Oli")],
        )
        session.send("Hallo.", WHEN, "Oli")
        session.send("Noch da.", WHEN, "Oli")
        prompt = engine.calls[0]
        self.assertIn("T1 | 27.12.2026 | 10:00 | Werkstatt | Oli", prompt)
        self.assertIn("Absender: Oli", prompt)
        self.assertIn("Assistent: Hallo.", engine.calls[1])
        session.close()

    def test_prompt_omits_live_cancellation_example(self):
        engine = FakeEngine([payload(antwort="Hallo.")])
        session = self.session(engine)
        self.store.insert_many(
            scope_for(self.key),
            [CalendarDraft("Werkstatt", date(2026, 12, 27), None, time(10, 0), "Oli")],
        )
        session.send("Hallo.", WHEN, "Oli")
        prompt = engine.calls[0]
        self.assertIn("T1 | 27.12.2026 | 10:00 | Werkstatt | Oli", prompt)
        self.assertNotIn("- Absagen:", prompt)
        self.assertNotIn('"aktion":"absagen"', prompt)
        session.close()


class CalendarIntentFlowTests(_Base):
    def setUp(self):
        super().setUp()
        add_seed(self.store, self.key)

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
        session = self.session(engine)
        result = session.send("Trag beides ein.", WHEN, "Oli")
        self.assertIn("Eingetragen", result.text)
        self.assertIn("Werkstatt", result.text)
        self.assertIn("Urlaub", result.text)
        events = session.state.appointments
        self.assertEqual(len(events), 6)
        by_title = {event.title: event for event in events}
        self.assertEqual(by_title["Werkstatt"].id, 5)
        self.assertEqual(by_title["Werkstatt"].owner, "Oli")
        self.assertEqual(by_title["Urlaub"].id, 6)
        self.assertEqual(by_title["Urlaub"].end, date(2027, 1, 12))
        session.close()

    def test_change_and_later_display_use_the_same_persisted_state(self):
        engine = FakeEngine(
            [
                payload(aktion="eintragen", termine=[new_event("Werkstatt", "2026-12-27", "10:00")]),
                payload(aktion="aendern", aenderungen=[{"id": 5, "uhrzeit": "11:00"}]),
                payload(aktion="anzeigen", von="2026-12-27", bis="2026-12-27"),
            ]
        )
        session = self.session(engine)
        session.send("Trag morgen um zehn Werkstatt ein.", WHEN, "Oli")
        changed = session.send("Doch lieber um elf.", WHEN, "Oli")
        self.assertIn("11:00 Uhr", changed.text)
        display = session.send("Was steht morgen an?", WHEN, "Oli")
        self.assertIn("Werkstatt", display.text)
        self.assertIn("11:00 Uhr", display.text)
        self.assertNotIn("10:00 Uhr", display.text)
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
        session = self.session(engine)
        session.send("Werkstatt und Chor.", WHEN, "Oli")
        result = session.send("Chor fällt aus.", WHEN, "Oli")
        self.assertIn("Abgesagt", result.text)
        self.assertFalse(any(event.title == "Chor" for event in session.state.appointments))
        session.close()

    def test_display_includes_running_multiday_event(self):
        engine = FakeEngine([payload(aktion="anzeigen", von="2026-12-26", bis="2026-12-26")])
        session = self.session(engine)
        result = session.send("Was steht heute an?", WHEN, "Oli")
        self.assertIn("Urlaub", result.text)
        self.assertIn("23.12.2026–02.01.2027", result.text)
        session.close()

    def test_answer_changes_nothing(self):
        engine = FakeEngine([payload(aktion="antworten", antwort="Morgen ist frei.")])
        session = self.session(engine)
        result = session.send("Ist morgen frei?", WHEN, "Oli")
        self.assertEqual(result.text, "Morgen ist frei.")
        self.assertEqual(len(session.state.appointments), 4)
        session.close()

    def test_prompt_forbids_false_execution_claims(self):
        self.assertIn("niemals behaupten", SYSTEM_PROMPT)
        self.assertIn("nach erfolgreicher Aktion", SYSTEM_PROMPT)

    def test_invalid_id_is_rejected_without_change(self):
        engine = FakeEngine(
            [payload(aktion="aendern", aenderungen=[{"id": 99, "uhrzeit": "11:00"}])]
        )
        session = self.session(engine)
        result = session.send("Ändere den Termin.", WHEN, "Oli")
        self.assertIn("nicht im übergebenen Kalenderauszug", result.text)
        self.assertEqual(len(session.state.appointments), 4)
        session.close()

    def test_failed_write_is_not_confirmed_and_does_not_change_state(self):
        engine = FakeEngine(
            [payload(aktion="aendern", aenderungen=[{"id": 3, "uhrzeit": "11:00"}])]
        )
        session = self.session(engine)
        with patch.object(self.store, "replace_many", side_effect=StoreError("kaputt")):
            result = session.send("Ändere den Beispieltermin.", WHEN, "Oli")
        self.assertIn("Speichern fehlgeschlagen", result.text)
        self.assertEqual(session.state.appointments[2].time, time(9, 0))
        session.close()

    def test_implausible_year_is_rejected_without_change(self):
        engine = FakeEngine(
            [payload(aktion="eintragen", termine=[new_event("Silvester", "3120-12-31")])]
        )
        session = self.session(engine)
        result = session.send("Am 31.12. ist Silvester.", WHEN, "Oli")
        self.assertIn("außerhalb", result.text)
        self.assertEqual(len(session.state.appointments), 4)
        session.close()

    def test_invalid_model_output_changes_nothing(self):
        engine = FakeEngine(["kein json"])
        session = self.session(engine)
        result = session.send("Hallo.", WHEN, "Oli")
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
        session = self.session(engine, key=SessionKey(1, 1))
        session.send("Trag Anna-Termin ein.", WHEN, "Anna")
        session.send("Trag Oli-Termin ein.", WHEN, "Oli")
        self.assertIn("Absender: Anna", engine.calls[0])
        self.assertIn("Absender: Oli", engine.calls[1])
        owners = [event.owner for event in session.state.appointments if event.id >= 5]
        self.assertEqual(owners, ["Anna", "Oli"])
        session.close()

    def test_reset_keeps_persisted_events(self):
        engine = FakeEngine([payload(aktion="antworten", antwort="Hallo.")])
        session = self.session(engine)
        session.send("Hallo.", WHEN, "Oli")
        session.reset()
        self.assertEqual(session.message_count, 0)
        self.assertEqual(len(session.state.appointments), 4)
        session.close()

    def test_list_all_includes_store_and_new_events(self):
        engine = FakeEngine([
            payload(aktion="eintragen", termine=[new_event("Probe", "1.5.2027")]),
            payload(aktion="anzeigen", alle=True),
        ])
        session = self.session(engine)
        session.send("Probe im Mai", WHEN)
        result = session.send("Zeige alle Termine", WHEN)
        self.assertIn("Alle Termine", result.text)
        self.assertEqual(result.text.count("• "), 5)
        self.assertIn("01.05.2027", result.text)
        self.assertIn("Urlaub", result.text)
        session.close()

    def test_both_date_formats_correct_same_event(self):
        for day in ("31.12.2026", "2026-12-31"):
            with self.subTest(day=day):
                engine = FakeEngine([
                    payload(aktion="eintragen", termine=[new_event("Probe", "2027-01-01")]),
                    payload(aktion="aendern", aenderungen=[{"id": 5, "datum": day}]),
                ])
                session = self.session(engine)
                session.send("Probe", WHEN)
                session.send("Verschieben", WHEN)
                probe = next(
                    event for event in session.state.appointments
                    if event.title == "Probe"
                )
                self.assertEqual((probe.id, probe.start), (5, date(2026, 12, 31)))
                session.close()

    def test_persistence_after_new_session(self):
        engine = FakeEngine([
            payload(aktion="eintragen", termine=[new_event("Werkstatt", "2027-01-02", "10:00")]),
        ])
        session = self.session(engine)
        session.send("Werkstatt eintragen.", WHEN, "Oli")
        session.close()
        reopened = CalendarSession(
            FakeEngine([]),
            TZ,
            "Europe/Berlin",
            4096,
            96,
            CalendarStore(self.store.path),
            self.key,
        )
        werkstatt = [
            event for event in reopened.state.appointments
            if event.title == "Werkstatt"
        ]
        self.assertEqual(len(werkstatt), 1)
        self.assertEqual(werkstatt[0].time, time(10, 0))
        reopened.close()


class CalendarIntentIdContextTests(_Base):
    def test_change_cannot_touch_id_outside_prompt_context(self):
        self.store.insert_many(
            scope_for(self.key),
            [
                CalendarDraft(
                    "Vergangen",
                    WHEN.date() - timedelta(days=10),
                    None,
                    None,
                    "Oli",
                )
            ],
        )
        engine = FakeEngine(
            [payload(aktion="aendern", aenderungen=[{"id": 1, "titel": "Neu"}])]
        )
        session = self.session(engine)
        result = session.send("Ändere den alten Termin.", WHEN, "Oli")
        self.assertIn("nicht im übergebenen Kalenderauszug", result.text)
        self.assertEqual(
            [(event.id, event.title) for event in session.state.appointments],
            [(1, "Vergangen")],
        )
        session.close()

    def test_mixed_allowed_and_omitted_ids_are_rejected_atomically(self):
        self.store.insert_many(
            scope_for(self.key),
            [
                CalendarDraft("Zukunft", date(2027, 1, 1), None, None, "Oli"),
                CalendarDraft(
                    "Vergangen",
                    WHEN.date() - timedelta(days=10),
                    None,
                    None,
                    "Oli",
                ),
            ],
        )
        engine = FakeEngine(
            [
                payload(
                    aktion="aendern",
                    aenderungen=[
                        {"id": 1, "titel": "Zukunft neu"},
                        {"id": 2, "titel": "Vergangen neu"},
                    ],
                )
            ]
        )
        session = self.session(engine)
        result = session.send("Ändere beide.", WHEN, "Oli")
        self.assertIn("nicht im übergebenen Kalenderauszug", result.text)
        self.assertEqual(
            [(event.id, event.title) for event in session.state.appointments],
            [(2, "Vergangen"), (1, "Zukunft")],
        )
        session.close()

    def test_cancel_with_omitted_id_is_rejected_atomically(self):
        self.store.insert_many(
            scope_for(self.key),
            [
                CalendarDraft("Zukunft", date(2027, 1, 1), None, None, "Oli"),
                CalendarDraft(
                    "Vergangen",
                    WHEN.date() - timedelta(days=10),
                    None,
                    None,
                    "Oli",
                ),
            ],
        )
        engine = FakeEngine([payload(aktion="absagen", ids=[1, 2])])
        session = self.session(engine)
        result = session.send("Lösche beide.", WHEN, "Oli")
        self.assertIn("nicht im übergebenen Kalenderauszug", result.text)
        self.assertEqual(len(session.state.appointments), 2)
        session.close()


class CalendarIntentScopeTests(_Base):
    def test_group_and_private_scopes_are_isolated(self):
        group = SessionKey(-1, None)
        private = SessionKey(1, 1)
        self.store.insert_many(
            scope_for(group),
            [CalendarDraft("Gruppe", date(2027, 1, 1), None, None, "Anna")],
        )
        self.store.insert_many(
            scope_for(private),
            [CalendarDraft("Privat", date(2027, 1, 2), None, None, "Oli")],
        )
        manager = CalendarIntentManager(
            FakeEngine([]), TZ, "Europe/Berlin", 4096, 96, self.store
        )
        self.assertEqual(
            [event.title for event in manager.get(group).state.appointments],
            ["Gruppe"],
        )
        self.assertEqual(
            [event.title for event in manager.get(private).state.appointments],
            ["Privat"],
        )
        manager.close()


class CalendarIntentContextTests(_Base):
    def test_large_calendar_is_trimmed_in_prompt_but_kept_in_store(self):
        scope = scope_for(self.key)
        drafts = [
            CalendarDraft(
                f"Fern-{index}",
                date(2027, 1, 1) + timedelta(days=index),
                None,
                None,
                "Oli",
            )
            for index in range(200)
        ]
        self.store.insert_many(scope, drafts)
        engine = FakeEngine([payload(aktion="antworten", antwort="Ok.")])
        session = self.session(engine, context=1200)
        session.send("Was ist geplant?", WHEN, "Oli")
        prompt = engine.calls[0]
        self.assertIn("Fern-0", prompt)
        self.assertNotIn("Fern-199", prompt)
        self.assertEqual(len(session.state.appointments), 200)
        session.close()

    def test_oversize_turn_preserves_calendar_and_history(self):
        engine = FakeEngine([payload(aktion="antworten", antwort="Hallo.")])
        session = self.session(engine)
        session.send("Hallo", WHEN, "Oli")
        before = (session.state.appointments, session.message_count)
        with self.assertRaises(ContextLimitError):
            session.send("X " * 5000, WHEN, "Oli")
        self.assertEqual(before, (session.state.appointments, session.message_count))
        self.assertEqual(len(engine.calls), 1)
        session.close()


class CalendarIntentCommandTests(_Base, unittest.IsolatedAsyncioTestCase):
    async def test_help_and_status_use_persistent_texts(self):
        from modules.telegram_bot import _handle_command

        engine = FakeEngine([])
        manager = CalendarIntentManager(
            engine, TZ, "Europe/Berlin", 4096, 96, self.store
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
        self.assertIn("dauerhaft in SQLite", message.replies[0])
        message.text = "/status"
        await _handle_command(update, context, config, manager)
        self.assertIn("Kalender · ", message.replies[-1])
        self.assertIn("Kalender: 0 Termine", message.replies[-1])
        manager.close()


class _CommandMessage:
    def __init__(self, text):
        self.text = text
        self.replies = []

    async def reply_text(self, text):
        self.replies.append(text)


class BudgetEngine(FakeEngine):
    def new_conversation(self, messages=None, **kwargs):
        conversation = super().new_conversation(messages, **kwargs)
        conversation.token_count_override = 4000
        return conversation


class CalendarIntentBudgetTests(_Base):
    def test_context_limit_is_checked_before_any_change(self):
        engine = BudgetEngine([
            payload(aktion="eintragen", termine=[new_event("Werkstatt", "2026-12-27")])
        ])
        session = self.session(engine)
        with self.assertRaises(ContextLimitError):
            session.send("Trag morgen um zehn Werkstatt ein.", WHEN, "Oli")
        self.assertEqual(session.message_count, 0)
        self.assertEqual(session.state.appointments, ())
        self.assertEqual(engine.calls, [])
        session.close()


if __name__ == "__main__":
    unittest.main()
