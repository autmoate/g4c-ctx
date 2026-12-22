import unittest
from types import SimpleNamespace

from modules.users import UserDirectory


def person(uid, name, username=""):
    return SimpleNamespace(id=uid, full_name=name, username=username)


class UserDirectoryTests(unittest.TestCase):
    def test_configured_label_wins(self):
        directory = UserDirectory({1: "Alice"})
        self.assertEqual(directory.label(person(1, "Anders")), "Alice")

    def test_learns_from_telegram(self):
        directory = UserDirectory()
        self.assertEqual(directory.label(person(2, "Bob", "bob")), "Bob")

    def test_duplicate_names_are_deterministic(self):
        directory = UserDirectory()
        directory.learn(person(20, "Alex"))
        directory.learn(person(10, "Alex"))
        self.assertEqual(directory.label(person(20, "Alex")), "Alex (2)")
        self.assertEqual(directory.label(person(10, "Alex")), "Alex")


if __name__ == "__main__":
    unittest.main()
