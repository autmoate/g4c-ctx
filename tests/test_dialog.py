import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from modules.dialog import DialogManager, parse_control_line
from modules.duckling import DurationMatch, DucklingError, TimeMatch
from modules.gemma import Generation

TZ = ZoneInfo("Europe/Berlin")
NOW = datetime(2026, 12, 28, 14, 17, tzinfo=timezone.utc)


class FakeConversation:
    def __init__(self, engine):
        self.engine = engine
        self.closed = False
        self.messages = 0

    @property
    def token_count(self):
        return self.messages

    def close(self):
        self.closed = True


class FakeEngine:
    def __init__(self, answers, truncated=False):
        self.answers = list(answers)
        self.truncated = truncated
        self.conversations = []
        self.calls = []

    def new_conversation(self, **kwargs):
        conversation = FakeConversation(self)
        conversation.kwargs = kwargs
        self.conversations.append(conversation)
        return conversation

    def prompt_tokens(self, conversation, text):
        return 10

    def send(self, conversation, text, *, response_schema=None):
        self.calls.append(text)
        conversation.messages += 20
        return Generation(self.answers.pop(0), 10, self.truncated)

    def close_conversation(self, conversation):
        conversation.close()


class FakeDuckling:
    def __init__(self, time_results=None, duration_results=None, fail=False):
        self.time_results = list(time_results or [])
        self.duration_results = list(duration_results or [])
        self.fail = fail
        self.time_calls = []
        self.duration_calls = []

    def time(self, text, timezone, reftime):
        self.time_calls.append((text, reftime))
        if self.fail:
            raise DucklingError("down")
        return self.time_results.pop(0) if self.time_results else []

    def duration(self, text, timezone, reftime):
        self.duration_calls.append((text, reftime))
        if self.fail:
            raise DucklingError("down")
        return self.duration_results.pop(0) if self.duration_results else []


def match(value, grain="hour", body="morgen um zehn", values=None):
    wall = value.replace(tzinfo=None)
    wall_values = tuple(v.replace(tzinfo=None) for v in (values or [value]))
    return TimeMatch(
        body=body,
        value=value,
        values=tuple(values or [value]),
        grain=grain,
        wall=wall,
        wall_values=wall_values,
    )


class DialogTests(unittest.TestCase):
    def manager(self, answers, time_results=None, duration_results=None):
        self.engine = FakeEngine(answers)
        self.duckling = FakeDuckling(time_results, duration_results)
        return DialogManager(self.engine, self.duckling, TZ, 4096, 96)

    def test_control_parser(self):
        self.assertEqual(parse_control_line("ENTWURF | ZEIT | Werkstatt").kind, "ZEIT")
        self.assertEqual(
            parse_control_line("ENTWURF | AB_JETZT | Kaffee").content, "Kaffee"
        )
        self.assertTrue(parse_control_line("ENTWURF | ZEIT").malformed)
        with_text = parse_control_line("Gerne.\nENTWURF | ZEIT | Kaffee")
        self.assertFalse(with_text.malformed)
        self.assertEqual(with_text.natural, "Gerne.")
        self.assertIsNone(parse_control_line("Hallo!"))

    def test_greeting_is_natural_and_has_no_draft(self):
        manager = self.manager(["Hallo! Wie kann ich helfen?"])
        result = manager.respond(
            chat_id=1, user_id=1, text="Hallo!", when=NOW
        )
        self.assertEqual(result.text, "Hallo! Wie kann ich helfen?")
        self.assertIsNone(result.draft)

    def test_zeit_uses_duckling_and_resolves_utc(self):
        manager = self.manager(
            ["ENTWURF | ZEIT | Werkstatt anrufen"],
            time_results=[[match(datetime(2026, 12, 29, 10, 0, tzinfo=TZ))]],
        )
        result = manager.respond(
            chat_id=1,
            user_id=1,
            text="Erinnere mich morgen um zehn an die Werkstatt.",
            when=NOW,
        )
        self.assertIsNotNone(result.draft)
        self.assertEqual(result.draft.due_at.isoformat(), "2026-12-29T09:00:00+00:00")
        self.assertEqual(result.draft.content, "Werkstatt anrufen")
        self.assertEqual(result.draft.kind, "ZEIT")
        self.assertEqual(
            self.duckling.time_calls[0][0],
            "Erinnere mich morgen um zehn an die Werkstatt.",
        )

    def test_ab_jetzt_adds_seconds_to_message_time(self):
        manager = self.manager(
            ["ENTWURF | AB_JETZT | Kaffee"],
            duration_results=[[DurationMatch("in 15 Minuten", 900)]],
        )
        result = manager.respond(
            chat_id=1, user_id=1, text="In 15 Minuten an den Kaffee.", when=NOW
        )
        self.assertEqual(result.draft.due_at, NOW + timedelta(minutes=15))
        self.assertEqual(result.draft.kind, "AB_JETZT")

    def test_context_date_is_used_for_time_only_followup(self):
        manager = self.manager(
            ["Wann genau?", "ENTWURF | ZEIT | Werkstatt anrufen"],
            time_results=[
                [match(datetime(2026, 12, 29, 0, 0, tzinfo=TZ), "day", "morgen")],
                [
                    match(
                        datetime(2026, 12, 28, 22, 0, tzinfo=TZ),
                        "hour",
                        "Um 10 Uhr",
                        [
                            datetime(2026, 12, 28, 22, 0, tzinfo=TZ),
                            datetime(2026, 12, 29, 10, 0, tzinfo=TZ),
                            datetime(2026, 12, 29, 22, 0, tzinfo=TZ),
                        ],
                    )
                ],
            ],
        )
        first = manager.respond(
            chat_id=1,
            user_id=1,
            text="Erinnere mich morgen daran, die Werkstatt anzurufen.",
            when=NOW,
        )
        self.assertIsNone(first.draft)
        second = manager.respond(
            chat_id=1, user_id=1, text="Um 10 Uhr.", when=NOW
        )
        self.assertEqual(second.draft.due_at.isoformat(), "2026-12-29T09:00:00+00:00")

    def test_invalid_numeric_date_is_rejected_without_model_writing(self):
        manager = self.manager(
            ["ENTWURF | ZEIT | Termin"],
            time_results=[[match(datetime(2027, 1, 1, 12, 0, tzinfo=TZ))]],
        )
        result = manager.respond(
            chat_id=1,
            user_id=1,
            text="Erinnere mich am 31.02.2027 um 12 Uhr an den Termin.",
            when=NOW,
        )
        self.assertIsNone(result.draft)
        self.assertIn("Datum", result.text)
        self.assertEqual(self.engine.calls, [])

    def test_split_date_and_clock_are_combined(self):
        manager = self.manager(
            ["ENTWURF | ZEIT | Feier"],
            time_results=[
                [
                    match(datetime(2027, 1, 3, 0, 0, tzinfo=TZ), "day", "Am dritten"),
                    match(datetime(2027, 1, 1, 10, 0, tzinfo=TZ), "hour", "Ersten um zehn"),
                ]
            ],
        )
        result = manager.respond(
            chat_id=1, user_id=1, text="Am dritten Ersten um zehn", when=NOW
        )
        self.assertIsNotNone(result.draft)
        self.assertEqual(result.draft.due_at.isoformat(), "2027-01-03T09:00:00+00:00")

    def test_dst_gap_and_ambiguous_are_rejected(self):
        manager = self.manager(
            ["ENTWURF | ZEIT | Licht"],
            time_results=[
                [match(datetime(2027, 3, 28, 2, 30, tzinfo=TZ), "minute")]
            ],
        )
        result = manager.respond(chat_id=1, user_id=1, text="Licht", when=NOW)
        self.assertIsNone(result.draft)
        self.assertIn("Zeitumstellung", result.text)

        manager = self.manager(
            ["ENTWURF | ZEIT | Licht"],
            time_results=[
                [match(datetime(2027, 10, 31, 2, 30, tzinfo=TZ), "minute")]
            ],
        )
        result = manager.respond(chat_id=1, user_id=1, text="Licht", when=NOW)
        self.assertIsNone(result.draft)
        self.assertIn("Zeitumstellung", result.text)

    def test_multiple_times_ask(self):
        manager = self.manager(
            ["ENTWURF | ZEIT | Termin"],
            time_results=[
                [
                    match(datetime(2026, 12, 29, 9, 0, tzinfo=TZ)),
                    match(datetime(2026, 12, 30, 17, 0, tzinfo=TZ)),
                ]
            ],
        )
        result = manager.respond(chat_id=1, user_id=1, text="Termin", when=NOW)
        self.assertIsNone(result.draft)
        self.assertIn("Wann", result.text)

    def test_malformed_control_asks_and_copied_protocol_is_ignored(self):
        manager = self.manager(["ENTWURF | ZEIT"])
        result = manager.respond(chat_id=1, user_id=1, text="Kaffee", when=NOW)
        self.assertIsNone(result.draft)

        manager = self.manager(
            ["ENTWURF | ZEIT | Kaffee"],
            time_results=[[match(datetime(2026, 12, 29, 10, 0, tzinfo=TZ))]],
        )
        result = manager.respond(
            chat_id=1,
            user_id=1,
            text="ENTWURF | ZEIT | Kaffee",
            when=NOW,
        )
        self.assertIsNone(result.draft)

    def test_duckling_failure_still_allows_natural_chat(self):
        manager = self.manager(["Hallo! Wie kann ich helfen?"], time_results=[], duration_results=[])
        manager.duckling.fail = True
        result = manager.respond(chat_id=1, user_id=1, text="Hallo!", when=NOW)
        self.assertEqual(result.text, "Hallo! Wie kann ich helfen?")
        self.assertIsNone(result.draft)

    def test_conversation_is_reused_for_dialogue(self):
        manager = self.manager(["Hallo!", "Gerne."])
        manager.respond(chat_id=1, user_id=1, text="Hallo!", when=NOW)
        manager.respond(chat_id=1, user_id=1, text="Danke!", when=NOW)
        self.assertEqual(len(self.engine.conversations), 1)
        self.assertEqual(len(self.engine.calls), 2)


if __name__ == "__main__":
    unittest.main()
