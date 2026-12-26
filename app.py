"""Start the local Telegram text chat with one warm Gemma engine."""
from __future__ import annotations

import argparse
import logging
import sys

from modules.config import ConfigError, load_config
from modules.gemma import GemmaEngine
from modules.calendar_intent import run_calendar_intent_bot
from modules.experiment import run_experiment_bot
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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--experiment", action="store_true")
    parser.add_argument("--calendar-intent", action="store_true")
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
    try:
        if args.calendar_intent:
            run_calendar_intent_bot(config, engine)
        elif args.experiment:
            run_experiment_bot(config, engine)
        else:
            run_bot(config, engine)
    except Exception as exc:
        logging.getLogger("g4c_ctx").error(
            "Bot beendet: %s", type(exc).__name__
        )
        return 1
    finally:
        engine.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
