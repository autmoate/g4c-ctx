import json
import tempfile
import unittest
from datetime import date, datetime, time
from pathlib import Path
from zoneinfo import ZoneInfo

from modules.context import ChatManager, ChatSession, SessionKey
from modules.storage import StateStore
from modules.summary import (
    Appointment,
    PendingTurn,
    SummaryError,
    SummaryState,
    _summary_user_prompt,
    format_state_data,
    format_state_text,
    parse_and_apply,
    preview_text,
)
from tests.test_chat import FakeEngine


def payload(**overrides):
    value = {"aenderungen": []}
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
        self.assertNotIn("T1", preview.text)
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
        self.assertNotIn("T1", commit.text)
        result = session.send("Was steht heute an?", self.after)
        self.assertIn("Werkstatt", result.text)
        self.assertNotIn("T1", result.text)
        self.assertEqual(len(engine.calls), 2)
        session.close()

    def test_two_events_are_sorted_and_correction_keeps_ref(self):
        engine = FakeEngine(
            [
                "Notiert.",
                payload(
                    aenderungen=[
                        change_new(1, "Werkstatt", "2026-12-21", "10:00"),
                        change_new(1, "Chorprobe", "2026-12-22", "09:00"),
                    ],
                ),
                "Korrigiert.",
                payload(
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
                    aenderungen=[
                        change_new(1, "Werkstatt", "2026-12-21", "11:30"),
                        change_new(1, "Chorprobe", "2026-12-22", "09:00"),
                    ],
                ),
                "Absage notiert.",
                payload(
                    aenderungen=[
                        {"vorgang": "absage", "quelle": 1, "referenz": "T2"}
                    ],
                ),
            ]
        )
        session = ChatSession(engine, self.tz, 4096, 96)
        session.send("Werkstatt morgen und Chorprobe übermorgen.", self.before)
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
                    aenderungen=[
                        change_new(9, "Werkstatt", "2026-12-21", "10:00")
                    ],
                ),
                payload(
                    aenderungen=[
                        change_new(9, "Werkstatt", "2026-12-21", "10:00")
                    ],
                ),
            ]
        )
        session = ChatSession(engine, self.tz, 4096, 96)
        session.send("Werkstatt morgen.", self.before)
        result = session.summary_commit(self.after)
        self.assertFalse(result.committed)
        self.assertIn("nicht möglich", result.text)
        self.assertEqual(session.state.appointments, ())
        self.assertEqual(session.pending_count, 1)
        self.assertEqual(session.roles, ["user", "assistant"])
        self.assertEqual(session.summary_status, "fehlgeschlagen")
        session.close()

    def test_invalid_json_keeps_state_and_pending(self):
        engine = FakeEngine(["Notiert.", "kein json", "kein json"])
        session = ChatSession(engine, self.tz, 4096, 96)
        session.send("Werkstatt morgen.", self.before)
        result = session.summary_commit(self.after)
        self.assertFalse(result.committed)
        self.assertIn("nicht möglich", result.text)
        self.assertEqual(session.state.appointments, ())
        self.assertEqual(session.pending_count, 1)
        self.assertEqual(session.summary_status, "fehlgeschlagen")
        session.close()

    def test_truncated_summary_retries_compact(self):
        engine = FakeEngine(
            [
                "Notiert.",
                "abgeschnitten",
                payload(
                    aenderungen=[
                        change_new(1, "Werkstatt", "2026-12-21", "10:00")
                    ]
                ),
            ],
            truncated=[False, True, False],
        )
        session = ChatSession(engine, self.tz, 4096, 96)
        session.send("Werkstatt morgen.", self.before)
        result = session.summary_commit(self.after)
        self.assertTrue(result.committed)
        self.assertEqual(len(engine.calls), 3)
        self.assertIn("extrem kurz", engine.calls[2])
        self.assertEqual(session.pending_count, 0)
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
        session.send("Werkstatt morgen.", self.before)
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
                    aenderungen=[
                        change_new(1, "Werkstatt", "2026-12-21", "10:00"),
                    ],
                ),
            ]
        )
        session = ChatSession(engine, self.tz, 4096, 96)
        session.send("Werkstatt morgen.", self.before)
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
                [PendingTurn(1, self.after, "Korrektur")],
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
                [PendingTurn(1, self.before, "Werkstatt morgen")],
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
        one.send("Werkstatt morgen.", self.before)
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
            session.send("Werkstatt morgen.", self.before, speaker="Alice")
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
                aenderungen=[change_new(1, "Werkstatt", "2026-12-21", "11:30")],
            ),
        ])
        manager = ChatManager(engine, self.tz, 4096, 96)
        key = SessionKey(-1001, None)
        first = manager.get(key, "Alice")
        second = manager.get(key, "Bob")
        self.assertIs(first, second)
        first.send("Werkstatt morgen.", self.before, speaker="Alice")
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
        session.send("Werkstatt morgen.", self.before, speaker="Alice")
        self.assertEqual(manager.consolidate_pending(self.after), 1)
        self.assertEqual(session.pending_count, 0)
        self.assertEqual(len(session.state.appointments), 1)
        manager.close()

    def test_display_state_hides_internal_refs_but_prompt_data_keeps_them(self):
        state = SummaryState(
            appointments=(
                Appointment(
                    "T7",
                    "Werkstatt",
                    date(2026, 12, 21),
                    time(10, 0),
                    1,
                    "Alice",
                ),
            ),
            next_ref=8,
        )
        self.assertIn("T7", format_state_data(state))
        visible = format_state_text(state)
        self.assertNotIn("T7", visible)
        self.assertIn("21.12.2026", visible)
        self.assertIn("Werkstatt", visible)


    def test_title_only_update_and_extended_cancel_cue(self):
        state = SummaryState(
            appointments=(
                Appointment(
                    "T1",
                    "Werkstatt",
                    date(2026, 12, 21),
                    time(10, 0),
                    1,
                    "Alice",
                ),
            ),
            next_ref=2,
            version=1,
        )
        changed = parse_and_apply(
            payload(
                aenderungen=[
                    change_move(1, "T1", title="Auto"),
                ]
            ),
            state,
            [PendingTurn(1, self.after, "Werkstatt heißt jetzt Auto.")],
            now=self.after,
        )
        self.assertEqual(changed.appointments[0].title, "Auto")
        removed = parse_and_apply(
            payload(
                aenderungen=[
                    {"vorgang": "absage", "quelle": 1, "referenz": "T1"}
                ]
            ),
            state,
            [PendingTurn(1, self.after, "Werkstatt stornieren.")],
            now=self.after,
        )
        self.assertEqual(removed.appointments, ())

    def test_summary_prompt_and_display_omit_past(self):
        state = SummaryState(
            appointments=(
                Appointment(
                    "T1",
                    "Alt",
                    date(2026, 12, 20),
                    time(9, 0),
                    1,
                    "Alice",
                ),
                Appointment(
                    "T2",
                    "Neu",
                    date(2026, 12, 21),
                    time(9, 0),
                    1,
                    "Alice",
                ),
            ),
            next_ref=3,
            version=1,
        )
        prompt = _summary_user_prompt(state, [], self.after)
        self.assertIn("Neu", prompt)
        self.assertNotIn("Alt", prompt)
        display = format_state_text(state, from_date=self.after.date())
        self.assertIn("Neu", display)
        self.assertNotIn("Alt", display)
        data = format_state_data(state, from_date=self.after.date())
        self.assertIn("T2", data)
        self.assertNotIn("T1", data)
        self.assertNotIn("Alt", preview_text(state, from_date=self.after.date()))


    def test_date_titles_times_and_generic_meta_are_sanitized(self):
        state = parse_and_apply(
            payload(
                aenderungen=[
                    change_new(1, "Silvester", "2026-12-31", "00:00")
                ],
            ),
            SummaryState(),
            [
                PendingTurn(
                    1, self.after, "Silvester am 31.12.2026", "ok"
                )
            ],
            now=self.after,
        )
        self.assertIsNone(state.appointments[0].time)
        self.assertEqual(state.appointments[0].title, "Silvester")
        with self.assertRaises(SummaryError):
            parse_and_apply(
                payload(
                    aenderungen=[
                        change_new(1, "31.12.2026", "2026-12-31")
                    ]
                ),
                SummaryState(),
                [
                    PendingTurn(
                        1, self.after, "Silvester am 31.12.2026", "ok"
                    )
                ],
                now=self.after,
            )

    def test_duplicate_new_appointment_is_ignored(self):
        state = SummaryState(
            appointments=(
                Appointment(
                    "T1",
                    "Reise",
                    date(2026, 12, 28),
                    time(12, 0),
                    1,
                    "Alice",
                ),
            ),
            next_ref=2,
            version=1,
        )
        result = parse_and_apply(
            payload(
                aenderungen=[
                    change_new(1, "Reise", "2026-12-28", "12:00")
                ]
            ),
            state,
            [PendingTurn(1, self.after, "Reise am 28.12. um 12 Uhr")],
            now=self.after,
        )
        self.assertEqual(len(result.appointments), 1)
        self.assertEqual(result.next_ref, 2)


    def test_trailing_question_does_not_hide_instruction(self):
        text = (
            "Für den 31.12. Silvester und für den 01.01. bitte Neujahr! "
            "31.12.2026 01.01.2027 Hast du das jetzt verstanden und eingetragen?"
        )
        state = parse_and_apply(
            payload(
                aenderungen=[
                    change_new(1, "Silvester", "2026-12-31"),
                    change_new(1, "Neujahr", "2027-01-01"),
                ]
            ),
            SummaryState(),
            [PendingTurn(1, self.after, text)],
            now=self.after,
        )
        self.assertEqual(
            [(item.title, item.date.isoformat()) for item in state.appointments],
            [("Silvester", "2026-12-31"), ("Neujahr", "2027-01-01")],
        )
        self.assertTrue(all(item.time is None for item in state.appointments))

    def test_meta_questions_are_ignored_and_retry_commits_clean(self):
        question = "Kannst du mir über dich und das dahinterliegende KI Modell erzählen?"
        engine = FakeEngine(
            [
                "Gerne.",
                payload(
                    aenderungen=[
                        change_new(1, "Frage über Gemma4", "2026-12-24")
                    ],
                ),
                payload(aenderungen=[]),
            ]
        )
        session = ChatSession(engine, self.tz, 4096, 96)
        session.send(question, self.before)
        result = session.summary_commit(self.after)
        self.assertTrue(result.committed)
        self.assertEqual(session.state.appointments, ())
        self.assertEqual(session.pending_count, 0)
        self.assertIn("extrem kurz", engine.calls[2])
        session.close()

    def test_question_with_temporal_cue_and_meta_absage_are_rejected(self):
        question = PendingTurn(1, self.after, "Was steht morgen an?")
        with self.assertRaises(SummaryError):
            parse_and_apply(
                payload(
                    aenderungen=[
                        change_new(1, "Was steht morgen an?", "2026-12-21")
                    ],
                ),
                SummaryState(),
                [question],
                now=self.after,
            )
        existing = SummaryState(
            appointments=(
                Appointment(
                    "T1",
                    "Werkstatt",
                    date(2026, 12, 21),
                    time(10, 0),
                    1,
                    "Alice",
                ),
            ),
            next_ref=2,
            version=1,
        )
        with self.assertRaises(SummaryError):
            parse_and_apply(
                payload(
                    aenderungen=[
                        {"vorgang": "absage", "quelle": 1, "referenz": "T1"}
                    ]
                ),
                existing,
                [PendingTurn(1, self.after, "Und der bot Token")],
                now=self.after,
            )

    def test_absurd_year_and_mixed_meta_batch(self):
        with self.assertRaises(SummaryError):
            parse_and_apply(
                payload(
                    aenderungen=[
                        change_new(1, "Werkstatt", "2426-12-24")
                    ]
                ),
                SummaryState(),
                [PendingTurn(1, self.after, "Werkstatt morgen")],
                now=self.after,
            )
        pending = [
            PendingTurn(1, self.after, "Was steht morgen an?"),
            PendingTurn(2, self.after, "Werkstatt morgen um zehn"),
        ]
        applied = parse_and_apply(
            payload(
                aenderungen=[
                    change_new(1, "Was steht morgen an?", "2026-12-21"),
                    change_new(2, "Werkstatt", "2026-12-21", "10:00"),
                ],
            ),
            SummaryState(),
            pending,
            now=self.after,
        )
        self.assertEqual(len(applied.appointments), 1)
        self.assertEqual(applied.appointments[0].title, "Werkstatt")
        self.assertEqual(applied.appointments[0].ref, "T1")

    def test_request_question_and_transcript_are_allowed(self):
        request = PendingTurn(
            1,
            self.after,
            "Kannst du morgen um zehn Werkstatt eintragen?",
        )
        applied = parse_and_apply(
            payload(
                aenderungen=[
                    change_new(1, "Werkstatt", "2026-12-22", "10:00")
                ]
            ),
            SummaryState(),
            [request],
            now=self.after,
        )
        self.assertEqual(applied.appointments[0].title, "Werkstatt")
        transcript = PendingTurn(
            1,
            self.after,
            "Trage für den 31.12. Silvester ein.",
        )
        applied_transcript = parse_and_apply(
            payload(
                aenderungen=[
                    change_new(1, "Silvester", "2026-12-31")
                ]
            ),
            SummaryState(),
            [transcript],
            now=self.after,
        )
        self.assertEqual(applied_transcript.appointments[0].title, "Silvester")

    def test_auto_summary_runs_at_threshold(self):
        engine = FakeEngine(
            [
                "Antwort eins.",
                payload(
                    aenderungen=[
                        change_new(1, "Werkstatt", "2026-12-21", "11:30")
                    ],
                ),
                "Antwort zwei.",
            ]
        )
        session = ChatSession(engine, self.tz, 4096, 96, 0.70)
        session.send("Werkstatt morgen.", self.before, speaker="Alice")
        session._conversation.token_count_override = 3000
        result = session.send("Und morgen?", self.after, speaker="Alice")
        self.assertEqual(result.text, "Antwort zwei.")
        self.assertEqual(len(session.state.appointments), 1)
        self.assertEqual(session.pending_count, 1)
        self.assertEqual(len(engine.calls), 3)
        session.close()



if __name__ == "__main__":
    unittest.main()
