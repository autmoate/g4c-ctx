"""Start the local Gemma and Parakeet Telegram assistant."""
from __future__ import annotations

import argparse
import logging
import sys

from modules.config import Config, ConfigError, load_config
from modules.context import ChatManager
from modules.duckling import DucklingClient
from modules.gemma import GemmaEngine
from modules.prompts import SYSTEM_PROMPT
from modules.reminder_store import ReminderStore
from modules.reminders import ReminderDrafts
from modules.stt import SttManager
from modules.telegram_bot import run_bot


def _configure_logging() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    for noisy in ("httpx", "httpcore"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    for noisy in ("telegram", "telegram.ext"):
        logging.getLogger(noisy).setLevel(logging.CRITICAL)


def _make_stt(config: Config) -> SttManager | None:
    if not config.parakeet_enabled or config.parakeet_python is None:
        return None
    return SttManager(
        python=config.parakeet_python,
        worker=config.parakeet_worker,
        model=config.parakeet_model,
        cache=config.parakeet_cache,
        host=config.parakeet_host,
        port=config.parakeet_port,
        start_timeout=config.parakeet_start_timeout,
        timeout=config.parakeet_timeout,
        max_bytes=config.parakeet_max_bytes,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args(argv)
    try:
        config = load_config()
    except ConfigError as exc:
        print(f"Konfigurationsfehler: {exc}", file=sys.stderr)
        return 78
    if args.check:
        print("Konfiguration ok.")
        return 0
    _configure_logging()
    logging.getLogger("g4c_ctx").info("Lade Gemma-Engine")
    engine = GemmaEngine(
        config.model_path,
        context_tokens=config.context_tokens,
        output_tokens=config.output_tokens,
    )
    manager = ChatManager(
        engine,
        system_prompt=SYSTEM_PROMPT,
        context_tokens=config.context_tokens,
        output_tokens=config.output_tokens,
    )
    duckling = DucklingClient(
        host=config.duckling_host,
        port=config.duckling_port,
        timeout=config.duckling_timeout,
    )
    try:
        store = ReminderStore(config.state_dir / "reminders.sqlite3")
    except Exception as exc:
        logging.getLogger("g4c_ctx").error(
            "Erinnerungsdatenbank konnte nicht geöffnet werden: %s",
            type(exc).__name__,
        )
        manager.close()
        engine.close()
        return 1
    drafts = ReminderDrafts()
    stt = _make_stt(config)
    try:
        if stt is not None and config.parakeet_preload:
            try:
                stt.ensure_started()
                logging.getLogger("g4c_ctx").info("Parakeet vorgeladen")
            except Exception as exc:
                logging.getLogger("g4c_ctx").error(
                    "Parakeet-Preload fehlgeschlagen: %s", type(exc).__name__
                )
        run_bot(config, manager, stt, duckling, store, drafts)
    except Exception as exc:
        logging.getLogger("g4c_ctx").error("Bot beendet: %s", type(exc).__name__)
        return 1
    finally:
        manager.close()
        if stt is not None:
            stt.close()
        store.close()
        engine.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
