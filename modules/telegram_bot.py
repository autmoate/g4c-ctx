"""Telegram transport, allowlist, shared group calendar and commands."""
from __future__ import annotations

import asyncio
import logging
import re
import time
from datetime import datetime

from telegram import Update
from telegram.ext import Application, ContextTypes, MessageHandler, filters

from modules.config import Config
from modules.context import ChatManager, ContextLimitError, SessionKey
from modules.gemma import GemmaEngine
from modules.scheduler import daily_summary_loop
from modules.storage import StateError, StateStore
from modules.summary import SummaryError
from modules.users import UserDirectory

log = logging.getLogger("g4c_ctx.bot")

COMMANDS = {"/start", "/help", "/reset", "/status", "/summary", "/deleteall"}
MAX_TEXT = 3500
DELETE_TTL = 120.0
_DELETE_REQUESTS: dict[tuple[SessionKey, int], float] = {}


def _is_allowed(update: Update, config: Config) -> bool:
    chat = update.effective_chat
    user = update.effective_user
    if chat is None or user is None or user.is_bot:
        return False
    if getattr(user, "is_anonymous", False):
        return False
    if chat.type == "private":
        return user.id in config.allowed_user_ids
    if chat.type in ("group", "supergroup"):
        return (
            user.id in config.allowed_user_ids
            and chat.id in config.allowed_group_ids
        )
    return False


def _mentioned(text: str, username: str) -> bool:
    if not text or not username:
        return False
    pattern = r"(?<!\w)" + re.escape("@" + username) + r"(?!\w)"
    return re.search(pattern, text, flags=re.IGNORECASE) is not None


def _strip_mention(text: str, username: str) -> str:
    if not text or not username:
        return text
    pattern = r"(?<!\w)" + re.escape("@" + username) + r"(?!\w)"
    return re.sub(pattern, "", text, flags=re.IGNORECASE).strip(" \t\n,.;:!?")


def _is_addressed(update: Update, bot_id: int | None, username: str) -> bool:
    chat = update.effective_chat
    message = update.effective_message
    if chat is None or message is None:
        return False
    if chat.type == "private":
        return True
    text = message.text or ""
    if text.startswith("/"):
        return True
    reply = message.reply_to_message
    if reply and reply.from_user and reply.from_user.id == bot_id:
        return True
    return _mentioned(text, username)


def _key(update: Update) -> SessionKey:
    chat = update.effective_chat
    user = update.effective_user
    if chat is None or user is None:
        raise ValueError("Update ohne Chat oder Absender.")
    if chat.type == "private":
        return SessionKey(chat_id=user.id, user_id=user.id)
    return SessionKey(chat_id=chat.id, user_id=None)


def _split_text(text: str, limit: int = MAX_TEXT) -> list[str]:
    clean = (text or "").strip()
    if not clean:
        return []
    chunks: list[str] = []
    while len(clean) > limit:
        cut = clean.rfind("\n", 0, limit)
        if cut < limit // 2:
            cut = clean.rfind(" ", 0, limit)
        if cut < limit // 2:
            cut = limit
        chunks.append(clean[:cut].rstrip())
        clean = clean[cut:].lstrip()
    if clean:
        chunks.append(clean)
    return chunks


def _command_for_me(text: str, username: str) -> str | None:
    head = (text or "").split(maxsplit=1)[0]
    if not head.startswith("/"):
        return None
    base, _, target = head.partition("@")
    if target and target.lower() != (username or "").lower():
        return None
    return base.lower()


def _message_time(update: Update, config: Config) -> datetime:
    message = update.effective_message
    when = getattr(message, "date", None) if message is not None else None
    if when is None:
        when = datetime.now(config.timezone)
    if when.tzinfo is None:
        when = when.replace(tzinfo=config.timezone)
    return when.astimezone(config.timezone)


def _looks_like_question(text: str) -> bool:
    clean = (text or "").strip().lower()
    if "?" in clean:
        return True
    return bool(
        re.search(
            r"\b(was|wann|wo|wer|wie|welche|welcher|welches|hast|habe|hat|"
            r"kannst|kann|könnte|gibt|ist|sind|muss|müssen|soll|sollen|"
            r"sag|zeig|nenne|liste|fass|erzähl|erzaehl)\b",
            clean,
        )
    )


async def _reply_chunks(message, text: str) -> None:
    for chunk in _split_text(text):
        await message.reply_text(chunk)


def _session_key(update: Update) -> SessionKey:
    return _key(update)


def _delete_key(update: Update) -> tuple[SessionKey, int]:
    user = update.effective_user
    return _session_key(update), user.id if user else 0


def _request_delete(update: Update, now: float) -> None:
    for key, expires in list(_DELETE_REQUESTS.items()):
        if expires < now:
            _DELETE_REQUESTS.pop(key, None)
    _DELETE_REQUESTS[_delete_key(update)] = now + DELETE_TTL


def _consume_delete(update: Update, now: float) -> bool:
    key = _delete_key(update)
    expires = _DELETE_REQUESTS.pop(key, None)
    return expires is not None and expires >= now


async def _react_ok(message) -> None:
    try:
        await message.set_reaction("✅")
    except Exception as exc:
        log.error("Reaction fehlgeschlagen: %s", type(exc).__name__)
        try:
            await message.reply_text("✅")
        except Exception:
            pass


async def _handle_command(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    config: Config,
    manager: ChatManager,
    label: str,
) -> None:
    message = update.effective_message
    text = (message.text or "").strip()
    command = _command_for_me(text, context.bot.username or "")
    if command not in COMMANDS:
        return
    if command in ("/start", "/help"):
        await _reply_chunks(
            message,
            "Gemma-Testchat aktiv.\n"
            "Schreib einfach auf Deutsch. Verlauf und unkonsolidierte Beiträge "
            "liegen im RAM; der letzte Summary-Stand liegt lokal in Markdown.\n"
            "Befehle: /reset, /status, /summary, /summary preview, /deleteall.",
        )
        return
    key = _session_key(update)
    if command == "/reset":
        try:
            manager.reset(key)
        except (StateError, OSError):
            await message.reply_text(
                "Der gespeicherte Stand ist nicht lesbar; Reset nicht ausgeführt."
            )
            return
        await message.reply_text(
            "Verlauf und unkonsolidierte Beiträge gelöscht. "
            "Der gespeicherte Stand wurde neu geladen."
        )
        return
    if command == "/status":
        try:
            session = manager.get(key, label)
        except (StateError, OSError):
            await message.reply_text("Der gespeicherte Stand ist nicht lesbar.")
            return
        await message.reply_text(
            f"Beiträge im RAM: {session.message_count}, unkonsolidiert: "
            f"{session.pending_count}, Termine im Stand: "
            f"{len(session.state.appointments)}. Modellkontext: "
            f"{config.context_tokens} Tokens."
        )
        return
    if command == "/deleteall":
        parts = text.split(maxsplit=1)
        arg = parts[1].strip().lower() if len(parts) > 1 else ""
        if arg == "confirm":
            if not _consume_delete(update, time.monotonic()):
                await message.reply_text(
                    "Keine gültige Freigabe. Zuerst /deleteall senden und "
                    "innerhalb von 120 Sekunden bestätigen."
                )
                return
            try:
                manager.deleteall(key)
            except (StateError, OSError):
                await message.reply_text(
                    "Der gespeicherte Stand konnte nicht gelöscht werden."
                )
                return
            await message.reply_text(
                "Der gespeicherte Stand wurde dauerhaft gelöscht."
            )
            return
        _request_delete(update, time.monotonic())
        await message.reply_text(
            "Achtung: /deleteall löscht den gespeicherten Kalenderstand "
            "dauerhaft, einschließlich Backup. Zum Bestätigen innerhalb von "
            "120 Sekunden /deleteall confirm senden."
        )
        return
    if command == "/summary":
        parts = text.split(maxsplit=1)
        arg = parts[1].strip().lower() if len(parts) > 1 else ""
        if arg not in ("", "preview"):
            await message.reply_text(
                "Verwendung: /summary oder /summary preview"
            )
            return
        try:
            session = manager.get(key, label)
        except (StateError, OSError):
            await message.reply_text("Der gespeicherte Stand ist nicht lesbar.")
            return
        await message.chat.send_action("typing")
        try:
            action = (
                session.summary_preview if arg == "preview" else session.summary_commit
            )
            result = await asyncio.to_thread(
                action, _message_time(update, config)
            )
        except SummaryError as exc:
            log.error("Zusammenfassung nicht übernommen: %s", type(exc).__name__)
            await message.reply_text(f"Zusammenfassung nicht übernommen: {exc}")
            return
        except (StateError, OSError):
            await message.reply_text(
                "Der gespeicherte Stand konnte nicht geschrieben werden. "
                "Bisheriger Stand und neue Beiträge bleiben erhalten."
            )
            return
        except Exception as exc:
            log.error("Zusammenfassung fehlgeschlagen: %s", type(exc).__name__)
            await message.reply_text(
                "Die Zusammenfassung ist fehlgeschlagen. Der bisherige Stand "
                "und alle neuen Beiträge bleiben erhalten."
            )
            return
        await _reply_chunks(message, result.text)


async def _handle_text(
    update: Update,
    config: Config,
    manager: ChatManager,
    username: str,
    label: str,
):
    message = update.effective_message
    text = (message.text or "").strip()
    if not text:
        return None
    text = _strip_mention(text, username) if username else text
    if not text:
        return None
    key = _session_key(update)
    try:
        session = manager.get(key, label)
    except (StateError, OSError):
        await message.reply_text("Der gespeicherte Stand ist nicht lesbar.")
        return None
    await message.chat.send_action("typing")
    try:
        result = await asyncio.to_thread(
            session.send, text, _message_time(update, config), label
        )
    except ContextLimitError:
        await message.reply_text(
            "Die Nachricht ist für den aktuellen Kontext zu lang. Bitte kürze sie "
            "oder starte mit /reset ein neues Gespräch."
        )
        return None
    except Exception as exc:
        log.error("Inferenz fehlgeschlagen: %s", type(exc).__name__)
        await message.reply_text(
            "Ich konnte gerade nicht antworten. Bitte versuch es noch einmal."
        )
        return None
    if result.trimmed:
        await message.reply_text(
            "Hinweis: Ältere Beiträge wurden wegen der Kontextgrenze entfernt."
        )
    if result.truncated:
        await message.reply_text(
            "Hinweis: Die Antwort hat das Ausgabelimit erreicht und kann "
            "unvollständig sein."
        )
    return result


async def _on_update(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    config: Config,
    manager: ChatManager,
    directory: UserDirectory,
) -> None:
    message = update.effective_message
    chat = update.effective_chat
    user = update.effective_user
    if message is None or chat is None or user is None:
        return
    if not _is_allowed(update, config):
        return
    bot = context.bot
    if not _is_addressed(update, bot.id, bot.username or ""):
        return
    label = directory.label(user)
    text = message.text or ""
    if text.startswith("/"):
        await _handle_command(update, context, config, manager, label)
        return
    if message.voice or message.audio or message.document:
        await message.reply_text(
            "Audio und Dateien sind in diesem ersten Textchat-Schritt noch nicht aktiv."
        )
        return
    if not text:
        return
    result = await _handle_text(
        update, config, manager, bot.username or "", label
    )
    if result is None:
        return
    if chat.type in ("group", "supergroup"):
        await _react_ok(message)
        if _looks_like_question(text) or "?" in result.text:
            await _reply_chunks(message, result.text)
        return
    await _reply_chunks(message, result.text)


def run_bot(config: Config, engine: GemmaEngine) -> None:
    manager = ChatManager(
        engine,
        config.timezone,
        config.context_tokens,
        config.output_tokens,
        store=StateStore(config.state_dir),
    )
    directory = UserDirectory(config.user_labels)

    async def post_init(application: Application):
        task = application.create_task(
            daily_summary_loop(manager, config.timezone),
            name="daily-summary",
        )
        application.bot_data["daily_summary_task"] = task

    async def post_shutdown(application: Application):
        task = application.bot_data.get("daily_summary_task")
        if task is not None:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    async def handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
        await _on_update(update, context, config, manager, directory)

    application = (
        Application.builder()
        .token(config.telegram_token)
        .post_init(post_init)
        .post_shutdown(post_shutdown)
        .build()
    )
    application.add_handler(MessageHandler(filters.ALL, handler))
    log.info("Textchat gestartet")
    try:
        application.run_polling(drop_pending_updates=True)
    finally:
        manager.close()
