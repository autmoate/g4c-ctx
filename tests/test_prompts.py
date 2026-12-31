import unittest

from modules.prompts import SYSTEM_PROMPT


class PromptTests(unittest.TestCase):
    def test_prompt_is_plain_and_forbids_storage_claims(self):
        self.assertIn("Verwende einfachen Text ohne Markdown.", SYSTEM_PROMPT)
        self.assertIn("Nur die App kann eine Speicherung bestätigen.", SYSTEM_PROMPT)
        self.assertIn("Behaupte niemals", SYSTEM_PROMPT)
        self.assertNotIn("JSON", SYSTEM_PROMPT)
        self.assertNotIn("{", SYSTEM_PROMPT)


if __name__ == "__main__":
    unittest.main()
