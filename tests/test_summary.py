import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from modules import prompts
from modules.context import ChatManager, ChatSession, SessionKey
from modules.storage import StateStore
from modules.summary import (
    PendingTurn,
    SummaryError,
    SummaryState,
    parse_and_apply,
)
from tests.test_chat import FakeEngine


def payload(**overrides):
    value = {
        "notiz": "",
        "offen": [],
        "aenderungen": [],
    }
    value.update(overrides)
    return json.dumps(value, ensure_ascii=False)


def change_new(source, title, day, clock=None):
    value = {
        "vorgang": "neu",
        "quelle": source,
        "titel": title,
        "datum": day,
    }
    if clock is not None:
        value["uhrzeit"] = clock
    return value


def change_move(source, ref, title=None, day=None, clock=None):
    value = {"vorgang": "verschieben", "quelle": source, "referenz": ref}
    if title is not None:
        value["titel"] = title
    if day is not None:
        value["datum"] = day
    if clock is not None:
        value["uhrzeit"] = clock
    return value


class SummaryFlowTests(unittest.TestCase):
    def setUp(self):
        self.tz = ZoneInfo("Europe/Berlin")
        self.before = datetime(2026, 12, 20, 23, 58, tzinfo=self.tz)
        self.after = datetime(2026, 12, 21, 0, 5, tzinfo=self.tz)

    def test_preview_does_not_commit_and_is_reused(self):
        engine = FakeEngine(
            [
                "Werkstatt notiert.",
                payload(
                    notiz="Werkstatt steht.",
                    aenderungen=[
                        change_new(1, "Werkstatt", "2026-12-21", "10:00")
                    ],
                ),
                "Antwort nach der Zusammenfassung.",
            ]
        )
        session = ChatSession(engine, self.tz, 4096, 96)
        session.send("Morgen um zehn ist die Werkstatt.", self.before)
        self.assertEqual(len(engine.calls), 1)
        preview = session.summary_preview(self.after)
        self.assertFalse(preview.committed)
        self.assertTrue(preview.generated)
        self.assertEqual(session.state.appointments, ())
        self.assertIn("Werkstatt", preview.text)
        self.assertIn("Vorschlag", preview.text)
        self.assertEqual(len(engine.calls), 2)
        again = session.summary_preview(self.after)
        self.assertFalse(again.generated)
        self.assertEqual(len(engine.calls), 2)
        commit = session.summary_commit(self.after)
        self.assertTrue(commit.committed)
        self.assertFalse(commit.generated)
        self.assertEqual(len(engine.calls), 2)
        self.assertEqual(session.pending_count, 0)
        self.assertEqual(session.roles, [])
        self.assertEqual(session.state.appointments[0].ref, "T1")
        self.assertIn("Gespeichert", commit.text)
        session.send("Was steht heute an?", self.after)
        latest = engine.conversations[-1].messages[0]["content"]
        self.assertIn("Gespeicherter Stand", latest)
        self.assertIn("T1", latest)
        self.assertIn("Werkstatt", latest)
        session.close()

    def test_two_events_are_sorted_and_correction_keeps_ref(self):
        engine = FakeEngine(
            [
                "Notiert.",
                payload(
                    notiz="Zwei Termine.",
                    aenderungen=[
                        change_new(1, "Werkstatt", "2026-12-21", "10:00"),
                        change_new(1, "Chorprobe", "2026-12-22", "09:00"),
                    ],
                ),
                "Korrigiert.",
                payload(
                    notiz="Werkstatt verschoben.",
                    aenderungen=[
                        change_move(1, "T1", clock="11:30")
                    ],
                ),
            ]
        )
        session = ChatSession(engine, self.tz, 4096, 96)
        session.send("Morgen zehn Werkstatt, Dienstag neun Chorprobe.", self.before)
        session.summary_commit(self.after)
        state = session.state
        self.assertEqual([item.title for item in state.appointments], ["Werkstatt", "Chorprobe"])
        self.assertEqual(state.appointments[0].ref, "T1")
        self.assertEqual(state.appointments[1].ref, "T2")
        session.send("Werkstatt doch erst um halb zwölf.", self.after)
        session.summary_commit(self.after)
        moved = session.state.appointments[0]
        self.assertEqual(moved.ref, "T1")
        self.assertEqual(moved.time.strftime("%H:%M"), "11:30")
        self.assertEqual(len(session.state.appointments), 2)
        session.close()

    def test_cancel_removes_only_the_referenced_event(self):
        engine = FakeEngine(
            [
                "Notiert.",
                payload(
                    notiz="Beide Termine.",
                    aenderungen=[
                        change_new(1, "Werkstatt", "2026-12-21", "11:30"),
                        change_new(1, "Chorprobe", "2026-12-22", "09:00"),
                    ],
                ),
                "Absage notiert.",
                payload(
                    notiz="Chorprobe entfällt.",
                    aenderungen=[
                        {"vorgang": "absage", "quelle": 1, "referenz": "T2"}
                    ],
                ),
            ]
        )
        session = ChatSession(engine, self.tz, 4096, 96)
        session.send("Werkstatt und Chorprobe.", self.before)
        session.summary_commit(self.after)
        session.send("Chorprobe fällt aus.", self.after)
        session.summary_commit(self.after)
        self.assertEqual(len(session.state.appointments), 1)
        self.assertEqual(session.state.appointments[0].ref, "T1")
        self.assertEqual(session.state.appointments[0].title, "Werkstatt")
        session.close()

    def test_missing_time_is_visible_and_kept(self):
        engine = FakeEngine(
            [
                "Notiert.",
                payload(
                    notiz="Ohne Uhrzeit.",
                    aenderungen=[
                        change_new(1, "Werkstatt", "2026-12-21")
                    ],
                ),
            ]
        )
        session = ChatSession(engine, self.tz, 4096, 96)
        session.send("Werkstatt am 21.", self.before)
        result = session.summary_commit(self.after)
        self.assertIn("Uhrzeit offen", result.text)
        self.assertIsNone(session.state.appointments[0].time)
        session.close()

    def test_invalid_source_keeps_state_and_pending(self):
        engine = FakeEngine(
            [
                "Notiert.",
                payload(
                    notiz="Falsche Quelle.",
                    aenderungen=[
                        change_new(9, "Werkstatt", "2026-12-21", "10:00")
                    ],
                ),
            ]
        )
        session = ChatSession(engine, self.tz, 4096, 96)
        session.send("Werkstatt.", self.before)
        result = session.summary_commit(self.after)
        self.assertFalse(result.committed)
        self.assertIn("nicht möglich", result.text)
        self.assertEqual(session.state.appointments, ())
        self.assertEqual(session.pending_count, 1)
        self.assertEqual(session.roles, ["user", "assistant"])
        self.assertEqual(session.summary_status, "fehlgeschlagen")
        session.close()

    def test_invalid_json_keeps_state_and_pending(self):
        engine = FakeEngine(["Notiert.", "kein json"])
        session = ChatSession(engine, self.tz, 4096, 96)
        session.send("Werkstatt.", self.before)
        result = session.summary_commit(self.after)
        self.assertFalse(result.committed)
        self.assertIn("nicht möglich", result.text)
        self.assertEqual(session.state.appointments, ())
        self.assertEqual(session.pending_count, 1)
        self.assertEqual(session.summary_status, "fehlgeschlagen")
        session.close()

    def test_summary_status_transitions(self):
        engine = FakeEngine(
            [
                "Notiert.",
                payload(
                    aenderungen=[
                        change_new(1, "Werkstatt", "2026-12-21", "10:00")
                    ]
                ),
            ]
        )
        session = ChatSession(engine, self.tz, 4096, 96)
        self.assertIsNone(session.summary_status)
        session.send("Werkstatt.", self.before)
        self.assertEqual(session.summary_status, "ausstehend")
        session._conversation.token_count_override = 3000
        self.assertEqual(session.summary_status, "fällig")
        result = session.summary_commit(self.after)
        self.assertTrue(result.committed)
        self.assertIsNone(session.summary_status)
        session.close()

    def test_duplicate_ref_is_rejected(self):
        engine = FakeEngine(
            [
                "Notiert.",
                payload(
                    notiz="Doppelt.",
                    aenderungen=[
                        change_new(1, "Werkstatt", "2026-12-21", "10:00"),
                    ],
                ),
            ]
        )
        session = ChatSession(engine, self.tz, 4096, 96)
        session.send("Werkstatt.", self.before)
        session.summary_commit(self.after)
        bad = payload(
            aenderungen=[
                change_move(1, "T1", clock="11:30"),
                change_move(1, "T1", clock="12:30"),
            ]
        )
        with self.assertRaises(SummaryError):
            parse_and_apply(
                bad,
                session.state,
                [PendingTurn(1, self.after, "Korrektur", "ok")],
            )
        session.close()

    def test_new_then_move_in_same_response_is_rejected(self):
        raw = payload(
            aenderungen=[
                change_new(1, "Werkstatt", "2026-12-21", "11:30"),
                change_move(1, "T1", clock="12:30"),
            ]
        )
        with self.assertRaises(SummaryError):
            parse_and_apply(
                raw,
                SummaryState(),
                [PendingTurn(1, self.before, "Werkstatt", "ok")],
            )

    def test_no_pending_does_not_call_model(self):
        engine = FakeEngine([])
        session = ChatSession(engine, self.tz, 4096, 96)
        result = session.summary_commit(self.after)
        self.assertFalse(result.generated)
        self.assertIn("Keine neuen Beiträge", result.text)
        self.assertEqual(len(engine.calls), 0)
        session.close()

    def test_summary_uses_original_message_time(self):
        engine = FakeEngine(
            [
                "Notiert.",
                payload(
                    notiz="Morgen bleibt der 21.",
                    aenderungen=[
                        change_new(1, "Werkstatt", "2026-12-21", "10:00")
                    ],
                ),
            ]
        )
        session = ChatSession(engine, self.tz, 4096, 96)
        session.send("Morgen um zehn Werkstatt.", self.before)
        session.summary_commit(self.after)
        summary_prompt = engine.calls[1]
        self.assertIn("20.12.2026, 23:58", summary_prompt)
        self.assertIn("Zeitpunkt der Nachricht", engine.conversations[0].messages[0]["content"])
        session.close()

    def test_two_chats_have_separate_states(self):
        engine = FakeEngine(
            [
                "A",
                "B",
                payload(
                    aenderungen=[
                        change_new(1, "Werkstatt", "2026-12-21", "10:00")
                    ]
                ),
            ]
        )
        manager = ChatManager(engine, self.tz, 4096, 96)
        one = manager.get(SessionKey(1, 11))
        two = manager.get(SessionKey(2, 12))
        one.send("Werkstatt.", self.before)
        two.send("Anderer Chat.", self.before)
        one.summary_commit(self.after)
        self.assertEqual(len(one.state.appointments), 1)
        self.assertEqual(two.state.appointments, ())
        manager.close()

    def test_persisted_state_is_loaded_and_reset_keeps_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = StateStore(tmp)
            engine = FakeEngine(
                [
                    "Notiert.",
                    payload(
                        notiz="Werkstatt steht.",
                        aenderungen=[
                            change_new(1, "Werkstatt", "2026-12-21", "11:30")
                        ],
                    ),
                ]
            )
            key = SessionKey(1, 11)
            session = ChatSession(
                engine,
                self.tz,
                4096,
                96,
                key=key,
                store=store,
                title="Kalender von Alice",
            )
            session.send("Werkstatt.", self.before, speaker="Alice")
            session.summary_commit(self.after)
            path = Path(tmp) / "summaries" / "summary_user_11.md"
            self.assertTrue(path.exists())
            self.assertIn("# Kalender von Alice (11)", path.read_text(encoding="utf-8"))
            self.assertIn("| Alice", path.read_text(encoding="utf-8"))
            restored = ChatSession(
                FakeEngine([]),
                self.tz,
                4096,
                96,
                key=key,
                store=store,
                title="Kalender von Alice",
            )
            self.assertEqual(restored.state.appointments[0].owner, "Alice")
            restored.reset()
            self.assertTrue(path.exists())
            self.assertEqual(len(restored.state.appointments), 1)
            restored.deleteall()
            self.assertFalse(path.exists())
            self.assertEqual(restored.state.appointments, ())
            restored.close()

    def test_group_uses_one_shared_state(self):
        engine = FakeEngine([
            "A",
            payload(
                notiz="Gruppe.",
                aenderungen=[change_new(1, "Werkstatt", "2026-12-21", "11:30")],
            ),
        ])
        manager = ChatManager(engine, self.tz, 4096, 96)
        key = SessionKey(-1001, None)
        first = manager.get(key, "Alice")
        second = manager.get(key, "Bob")
        self.assertIs(first, second)
        first.send("Werkstatt.", self.before, speaker="Alice")
        first.summary_commit(self.after)
        self.assertEqual(second.state.appointments[0].owner, "Alice")
        manager.close()

    def test_scheduler_consolidates_pending_only(self):
        engine = FakeEngine([
            "Notiert.",
            payload(
                aenderungen=[change_new(1, "Werkstatt", "2026-12-21", "11:30")]
            ),
        ])
        manager = ChatManager(engine, self.tz, 4096, 96)
        session = manager.get(SessionKey(1, 11), "Alice")
        self.assertEqual(manager.consolidate_pending(self.after), 0)
        session.send("Werkstatt.", self.before, speaker="Alice")
        self.assertEqual(manager.consolidate_pending(self.after), 1)
        self.assertEqual(session.pending_count, 0)
        self.assertEqual(len(session.state.appointments), 1)
        manager.close()

    def test_auto_summary_runs_at_threshold(self):
        engine = FakeEngine(
            [
                "Antwort eins.",
                payload(
                    notiz="Konsolidiert.",
                    aenderungen=[
                        change_new(1, "Werkstatt", "2026-12-21", "11:30")
                    ],
                ),
                "Antwort zwei.",
            ]
        )
        session = ChatSession(engine, self.tz, 4096, 96, 0.70)
        session.send("Werkstatt.", self.before, speaker="Alice")
        session._conversation.token_count_override = 3000
        result = session.send("Und morgen?", self.after, speaker="Alice")
        self.assertEqual(result.text, "Antwort zwei.")
        self.assertEqual(len(session.state.appointments), 1)
        self.assertEqual(session.pending_count, 1)
        self.assertEqual(len(engine.calls), 3)
        session.close()



if __name__ == "__main__":
    unittest.main()
