"""Natural Gemma chat experiment without structured output or calendar writes."""
from __future__ import annotations

import logging
import threading
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from types import SimpleNamespace

from telegram import Update
from telegram.ext import Application, ContextTypes, MessageHandler, filters

from modules.config import Config
from modules.context import ContextLimitError, TurnResult
from modules.formatting import plain_telegram_text
from modules.gemma import GemmaEngine
from modules.stt import SttManager
from modules.telegram_bot import _on_update
from modules.users import UserDirectory

log = logging.getLogger("g4c_ctx.experiment")

WEEKDAYS = (
    "Montag",
    "Dienstag",
    "Mittwoch",
    "Donnerstag",
    "Freitag",
    "Samstag",
    "Sonntag",
)

BASE_PROMPT = """Du bist mein persönlicher Kalenderassistent in Telegram.
Sprich natürlich, freundlich und knapp auf Deutsch. Duze mich.
Dein Kalender und unser bisheriges Gespräch bilden dein Gedächtnis.
Berücksichtige bei jeder Antwort den aktuellen Stand einschließlich
meiner letzten eindeutigen Änderungen.
Behalte Termine mit ihrem Anlass, Datum, gegebenenfalls Zeitraum
und ihrer Uhrzeit im Blick. Erfinde keine fehlenden Angaben.
Beachte den zeitlichen Bezug meiner Nachrichten. Datumsangaben
folgen der deutschen Schreibweise. Sprachnachrichten können
ausgeschriebene Zahlen und Transkriptionsfehler enthalten.
Unterscheide Fragen, Überlegungen und verbindliche Terminwünsche.
Frage kurz nach, wenn eine wichtige Angabe wirklich unklar ist.
Bestätige Änderungen knapp mit den tatsächlich verstandenen
Termindaten. Bei Fragen antworte direkt anhand des Kalenders.
In diesem Experiment wird nichts dauerhaft gespeichert. Der unten
stehende Kalender ist ein fester synthetischer Ausgangsstand. Wenn
ich einen Termin hinzufüge oder ändere, merke ihn dir im Gespräch,
behaupte aber nicht, du hättest ihn dauerhaft gespeichert.
Antworte als einfacher Telegram-Text ohne technische Metadaten."""


def _german_date(value: date) -> str:
    return value.strftime("%d.%m.%Y")


def _calendar_lines(today: date) -> list[str]:
    start = today - timedelta(days=3)
    end = today + timedelta(days=7)
    return [
        f"{_german_date(start)}–{_german_date(end)} | Urlaub",
        f"{_german_date(today + timedelta(days=2))} 12:00 | Besuch",
        f"{_german_date(today + timedelta(days=9))} 09:00 | Beispieltermin",
        f"{_german_date(today + timedelta(days=10))} 12:00 | Onlinebesprechung",
    ]


def _time_context(now: datetime, timezone_name: str) -> str:
    today = now.date()
    tomorrow = today + timedelta(days=1)
    overmorrow = today + timedelta(days=2)
    return (
        f"Aktuelle Ortszeit: {WEEKDAYS[now.weekday()]}, "
        f"{_german_date(today)}, {now:%H:%M} Uhr\n"
        f"Zeitzone: {timezone_name}\n"
        f"Heute: {WEEKDAYS[today.weekday()]}, {_german_date(today)}\n"
        f"Morgen: {WEEKDAYS[tomorrow.weekday()]}, {_german_date(tomorrow)}\n"
        f"Übermorgen: {WEEKDAYS[overmorrow.weekday()]}, "
        f"{_german_date(overmorrow)}"
    )


def _system_prompt(now: datetime, timezone_name: str) -> str:
    calendar = "\n".join(_calendar_lines(now.date()))
    return (
        BASE_PROMPT
        + "\n\nKalender (synthetischer Ausgangsstand):\n"
        + calendar
    )


def _turn_message(text: str, now: datetime, timezone_name: str) -> str:
    return _time_context(now, timezone_name) + "\n\n" + (text or "").strip()


@dataclass(frozen=True)
class ExperimentState:
    appointments: tuple[str, ...] = ()


class ExperimentSession:
    def __init__(
        self,
        engine: GemmaEngine,
        timezone,
        timezone_name: str,
        context_tokens: int,
        output_tokens: int,
    ):
        self.engine = engine
        self.timezone = timezone
        self.timezone_name = timezone_name
        self.context_tokens = context_tokens
        self.output_tokens = output_tokens
        self._history: list[dict[str, str]] = []
        self._conversation = None
        self._system_prompt = ""
        self._lock = threading.RLock()

    def _ensure_conversation(self, now: datetime) -> None:
        if self._conversation is not None:
            return
        self._system_prompt = _system_prompt(now, self.timezone_name)
        self._conversation = self.engine.new_conversation(
            system_prompt=self._system_prompt,
            max_output_tokens=self.output_tokens,
            constrained_json=False,
        )

    def _prompt_tokens(self, text: str) -> int:
        return self.engine.prompt_tokens(self._conversation, text)

    def _rebuild(self) -> None:
        old = self._conversation
        self._conversation = self.engine.new_conversation(
            self._history,
            system_prompt=self._system_prompt,
            max_output_tokens=self.output_tokens,
            constrained_json=False,
        )
        self.engine.close_conversation(old)

    def _needed_tokens(self, text: str) -> int:
        return (
            int(self._conversation.token_count)
            + self._prompt_tokens(text)
            + self.output_tokens
        )

    def _fit(self, text: str) -> bool:
        original = list(self._history)
        trimmed = False
        try:
            while self._needed_tokens(text) > self.context_tokens:
                if len(self._history) < 2:
                    raise ContextLimitError(
                        "Die Nachricht passt nicht in den verfügbaren Kontext."
                    )
                del self._history[:2]
                self._rebuild()
                trimmed = True
        except ContextLimitError:
            if self._history != original:
                self._history = original
                self._rebuild()
            raise
        return trimmed

    def send(self, text: str, when: datetime, speaker: str = "du") -> TurnResult:
        if when.tzinfo is None:
            raise ValueError("Nachrichtenzeit benötigt eine Zeitzone.")
        with self._lock:
            self._ensure_conversation(when)
            message = _turn_message(text, when, self.timezone_name)
            trimmed = self._fit(message)
            try:
                result = self.engine.send(self._conversation, message)
            except Exception:
                self._rebuild()
                raise
            answer = plain_telegram_text(result.text)
            self._history.extend(
                [
                    {"role": "user", "content": message},
                    {"role": "assistant", "content": answer},
                ]
            )
            return TurnResult(
                text=answer,
                trimmed=trimmed,
                output_tokens=result.output_tokens,
                truncated=result.truncated,
            )

    def reset(self) -> None:
        with self._lock:
            if self._conversation is not None:
                self.engine.close_conversation(self._conversation)
            self._conversation = None
            self._system_prompt = ""
            self._history.clear()

    def deleteall(self) -> None:
        self.reset()

    def summary_preview(self, now: datetime) -> SimpleNamespace:
        return SimpleNamespace(
            text=(
                "Im natürlichen Experiment gibt es keine Summary. "
                "Der Kalender wird nicht automatisch geschrieben."
            )
        )

    def summary_commit(self, now: datetime) -> SimpleNamespace:
        return self.summary_preview(now)

    def close(self) -> None:
        with self._lock:
            if self._conversation is not None:
                self.engine.close_conversation(self._conversation)
                self._conversation = None

    @property
    def token_count(self) -> int:
        with self._lock:
            if self._conversation is None:
                return 0
            return int(self._conversation.token_count)

    @property
    def message_count(self) -> int:
        with self._lock:
            return len(self._history)

    @property
    def pending_count(self) -> int:
        return 0

    @property
    def summary_status(self) -> None:
        return None

    @property
    def state(self) -> ExperimentState:
        return ExperimentState(
            appointments=tuple(
                _calendar_lines(datetime.now(self.timezone).date())
            )
        )

    @property
    def roles(self) -> list[str]:
        with self._lock:
            return [item["role"] for item in self._history]


class ExperimentManager:
    experiment = True

    def __init__(
        self,
        engine: GemmaEngine,
        timezone,
        timezone_name: str,
        context_tokens: int,
        output_tokens: int,
    ):
        self.engine = engine
        self.timezone = timezone
        self.timezone_name = timezone_name
        self.context_tokens = context_tokens
        self.output_tokens = output_tokens
        self._sessions: dict = {}
        self._lock = threading.Lock()

    def get(self, key, label: str = "") -> ExperimentSession:
        with self._lock:
            session = self._sessions.get(key)
            if session is None:
                session = ExperimentSession(
                    self.engine,
                    self.timezone,
                    self.timezone_name,
                    self.context_tokens,
                    self.output_tokens,
                )
                self._sessions[key] = session
            return session

    def reset(self, key) -> None:
        with self._lock:
            session = self._sessions.get(key)
        if session is not None:
            session.reset()

    def deleteall(self, key) -> None:
        with self._lock:
            session = self._sessions.get(key)
        if session is not None:
            session.deleteall()

    def close(self) -> None:
        with self._lock:
            sessions = list(self._sessions.values())
            self._sessions.clear()
        for session in sessions:
            session.close()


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


def run_experiment_bot(config: Config, engine: GemmaEngine) -> None:
    manager = ExperimentManager(
        engine,
        config.timezone,
        config.timezone_name,
        config.context_tokens,
        config.output_tokens,
    )
    directory = UserDirectory(config.user_labels)
    stt = _make_stt(config)
    if stt is not None and config.parakeet_preload:
        try:
            stt.ensure_started()
            log.info("Parakeet vorgeladen")
        except Exception as exc:
            log.error("Parakeet-Preload fehlgeschlagen: %s", type(exc).__name__)

    async def handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
        await _on_update(update, context, config, manager, directory, stt)

    application = Application.builder().token(config.telegram_token).build()
    application.add_handler(MessageHandler(filters.ALL, handler))
    log.info("Natürlicher Experimentchat gestartet")
    try:
        application.run_polling(drop_pending_updates=True)
    finally:
        manager.close()
        if stt is not None:
            stt.close()
