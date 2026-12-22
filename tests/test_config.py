import tempfile
import unittest
from pathlib import Path

from modules.config import ConfigError, load_config, parse_ids


class ConfigTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.model = Path(self.tmp.name) / "model.litertlm"
        self.model.write_bytes(b"test")
        self.base = {
            "TELEGRAM_BOT_TOKEN": "123:fake",
            "TELEGRAM_ALLOWED_USER_IDS": "1,2",
            "GEMMA_MODEL_PATH": str(self.model),
        }

    def tearDown(self):
        self.tmp.cleanup()

    def test_valid_private_configuration(self):
        cfg = load_config(self.base)
        self.assertEqual(cfg.allowed_user_ids, frozenset({1, 2}))
        self.assertEqual(cfg.allowed_group_ids, frozenset())
        self.assertEqual(cfg.context_tokens, 4096)
        self.assertEqual(cfg.output_tokens, 320)

    def test_user_labels(self):
        env = dict(self.base, TELEGRAM_USER_LABELS="1:Alice,2:Bob")
        cfg = load_config(env)
        self.assertEqual(cfg.user_labels, {1: "Alice", 2: "Bob"})

    def test_unknown_label_fails_closed(self):
        env = dict(self.base, TELEGRAM_USER_LABELS="99:Alice")
        with self.assertRaises(ConfigError):
            load_config(env)

    def test_broken_label_fails_closed(self):
        env = dict(self.base, TELEGRAM_USER_LABELS="1")
        with self.assertRaises(ConfigError):
            load_config(env)

    def test_negative_group_ids_are_exact(self):
        env = dict(self.base, TELEGRAM_ALLOWED_GROUP_IDS="-100123,-42")
        cfg = load_config(env)
        self.assertEqual(cfg.allowed_group_ids, frozenset({-100123, -42}))

    def test_legacy_names_are_accepted(self):
        env = {
            "G4C_TELEGRAM_BOT_TOKEN": "123:fake",
            "G4C_ALLOWED_USER_IDS": "7",
            "G4C_ALLOWED_CHAT_IDS": "-1009",
            "GEMMA_MODEL_PATH": str(self.model),
        }
        cfg = load_config(env)
        self.assertEqual(cfg.allowed_user_ids, frozenset({7}))
        self.assertEqual(cfg.allowed_group_ids, frozenset({-1009}))

    def test_missing_token_fails_closed(self):
        env = dict(self.base)
        env.pop("TELEGRAM_BOT_TOKEN")
        with self.assertRaises(ConfigError):
            load_config(env)

    def test_empty_user_list_fails_closed(self):
        env = dict(self.base, TELEGRAM_ALLOWED_USER_IDS="")
        with self.assertRaises(ConfigError):
            load_config(env)

    def test_invalid_ids_fail_closed(self):
        with self.assertRaises(ConfigError):
            parse_ids("1,abc", "users", required=True)
        with self.assertRaises(ConfigError):
            parse_ids("0", "users", required=True)

    def test_missing_model_fails_closed(self):
        env = dict(self.base, GEMMA_MODEL_PATH=str(Path(self.tmp.name) / "missing"))
        with self.assertRaises(ConfigError):
            load_config(env)

    def test_environment_is_not_discovered_implicitly(self):
        with self.assertRaises(ConfigError):
            load_config({})


if __name__ == "__main__":
    unittest.main()
