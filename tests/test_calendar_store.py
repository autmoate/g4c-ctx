import tempfile
import unittest
from datetime import date, time
from pathlib import Path

from modules.calendar_store import (
    CalendarDraft,
    CalendarEvent,
    CalendarStore,
    StoreError,
    scope_for,
)
from modules.context import SessionKey


class CalendarStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "calendar.sqlite3"
        self.store = CalendarStore(self.path)
        self.scope = scope_for(SessionKey(10, 10))
        self.other = scope_for(SessionKey(11, 11))

    def tearDown(self):
        self.tmp.cleanup()

    def draft(self, title, day, end=None, clock=None, owner="Oli"):
        return CalendarDraft(title, day, end, clock, owner)

    def test_insert_reload_and_scope_isolation(self):
        saved = self.store.insert_many(
            self.scope,
            [
                self.draft("Werkstatt", date(2026, 12, 27), clock=time(10, 0)),
                self.draft("Urlaub", date(2026, 12, 23), date(2027, 1, 2), owner="Anna"),
            ],
        )
        self.assertEqual([event.title for event in saved], ["Werkstatt", "Urlaub"])
        self.assertEqual([event.id for event in saved], [1, 2])
        self.store.insert_many(
            self.other,
            [self.draft("Andere", date(2026, 12, 28))],
        )
        self.assertEqual(len(self.store.all(self.scope)), 2)
        self.assertEqual(len(self.store.all(self.other)), 1)
        all_events = self.store.all(self.scope)
        by_title = {event.title: event for event in all_events}
        self.assertEqual(by_title["Werkstatt"].time, time(10, 0))
        self.assertEqual(by_title["Urlaub"].owner, "Anna")

    def test_context_hides_past_but_keeps_running_and_future(self):
        self.store.insert_many(
            self.scope,
            [
                self.draft("Vergangen", date(2026, 12, 1)),
                self.draft("Laufend", date(2026, 12, 20), date(2027, 1, 2)),
                self.draft("Zukunft", date(2027, 1, 5)),
            ],
        )
        titles = [event.title for event in self.store.context(self.scope, date(2026, 12, 27))]
        self.assertEqual(titles, ["Laufend", "Zukunft"])
        self.assertEqual(len(self.store.all(self.scope)), 3)

    def test_between_includes_overlapping_multiday_event(self):
        self.store.insert_many(
            self.scope,
            [
                self.draft("Urlaub", date(2026, 12, 23), date(2027, 1, 2)),
                self.draft("Kurz", date(2026, 12, 28)),
            ],
        )
        events = self.store.between(
            self.scope, date(2026, 12, 27), date(2026, 12, 27)
        )
        self.assertEqual([event.title for event in events], ["Urlaub"])

    def test_replace_and_delete_are_scoped(self):
        saved = self.store.insert_many(
            self.scope, [self.draft("Werkstatt", date(2026, 12, 27))]
        )
        changed = self.store.replace_many(
            self.scope,
            [
                CalendarEvent(
                    saved[0].id,
                    "Werkstatt",
                    date(2026, 12, 27),
                    None,
                    time(11, 0),
                    "Oli",
                )
            ],
        )
        self.assertEqual(changed[0].time, time(11, 0))
        with self.assertRaises(StoreError):
            self.store.replace_many(
                self.other,
                [
                    CalendarEvent(
                        saved[0].id,
                        "Falsch",
                        date(2026, 12, 27),
                        None,
                        None,
                        "Oli",
                    )
                ],
            )
        self.assertEqual(self.store.all(self.scope)[0].title, "Werkstatt")
        removed = self.store.delete_many(self.scope, [saved[0].id])
        self.assertEqual([event.title for event in removed], ["Werkstatt"])
        self.assertEqual(self.store.all(self.scope), [])
        self.assertEqual(self.store.all(self.other), [])

    def test_persistence_after_new_store_instance(self):
        self.store.insert_many(
            self.scope, [self.draft("Werkstatt", date(2026, 12, 27))]
        )
        reopened = CalendarStore(self.path)
        self.assertEqual([event.title for event in reopened.all(self.scope)], ["Werkstatt"])

    def test_delete_missing_id_does_not_partially_delete(self):
        self.store.insert_many(
            self.scope,
            [
                self.draft("Eins", date(2026, 12, 27)),
                self.draft("Zwei", date(2026, 12, 28)),
            ],
        )
        with self.assertRaises(StoreError):
            self.store.delete_many(self.scope, [1, 99])
        self.assertEqual(
            [event.title for event in self.store.all(self.scope)],
            ["Eins", "Zwei"],
        )


if __name__ == "__main__":
    unittest.main()
