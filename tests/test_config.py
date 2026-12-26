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
        self.assertEqual(cfg.auto_summary_ratio, 0.70)

    def test_user_labels(self):
        env = dict(self.base, TELEGRAM_USER_LABELS="1:Alice,2:Bob")
        cfg = load_config(env)
        self.assertEqual(cfg.user_labels, {1: "Alice", 2: "Bob"})

    def test_auto_summary_ratio_is_validated(self):
        env = dict(self.base, AUTO_SUMMARY_RATIO="0.65")
        self.assertEqual(load_config(env).auto_summary_ratio, 0.65)
        with self.assertRaises(ConfigError):
            load_config(dict(self.base, AUTO_SUMMARY_RATIO="0.95"))

    def test_parakeet_requires_files_when_enabled(self):
        worker = Path(self.tmp.name) / "worker.py"
        worker.write_text("", encoding="utf-8")
        parakeet_model = Path(self.tmp.name) / "parakeet.litertlm"
        parakeet_model.write_text("", encoding="utf-8")
        python = Path("/usr/bin/python3")
        env = dict(
            self.base,
            PARAKEET_ENABLED="1",
            PARAKEET_VENV_PYTHON=str(python),
            PARAKEET_WORKER=str(worker),
            PARAKEET_MODEL_PATH=str(parakeet_model),
            STATE_DIR=self.tmp.name,
        )
        cfg = load_config(env)
        self.assertTrue(cfg.parakeet_enabled)
        self.assertTrue(cfg.parakeet_preload)
        self.assertEqual(cfg.parakeet_port, 8093)
        with self.assertRaises(ConfigError):
            load_config(dict(env, PARAKEET_MODEL_PATH=str(Path(self.tmp.name) / "missing")))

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


    def test_explicit_empty_user_list_blocks_legacy_value(self):
        env = dict(
            self.base,
            TELEGRAM_ALLOWED_USER_IDS="",
            G4C_ALLOWED_USER_IDS="7",
        )
        with self.assertRaises(ConfigError):
            load_config(env)

    def test_explicit_empty_group_list_blocks_legacy_value(self):
        env = dict(
            self.base,
            TELEGRAM_ALLOWED_GROUP_IDS="",
            G4C_ALLOWED_CHAT_IDS="-1001",
        )
        self.assertEqual(load_config(env).allowed_group_ids, frozenset())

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
