"""Telegram transport, allowlist, shared group calendar and commands."""
from __future__ import annotations

import asyncio
import logging
import re
from datetime import datetime
from typing import TYPE_CHECKING

from telegram import Update
from telegram.ext import ContextTypes

from modules.config import Config
from modules.context import ContextLimitError, SessionKey
from modules.formatting import plain_telegram_text
from modules.stt import SttError, SttManager
from modules.users import UserDirectory

if TYPE_CHECKING:
    from modules.calendar_intent import CalendarIntentManager

log = logging.getLogger("g4c_ctx.bot")

COMMANDS = {"/start", "/help", "/reset", "/status"}
MAX_TEXT = 3500
SLOW_STATUS_SECONDS = 9.0
SLOW_STATUS_TEXT = "Einen Moment…"


def _is_allowed(update: Update, config: Config) -> bool:
    chat = update.effective_chat
    user = update.effective_user
    if chat is None or user is None or user.is_bot:
        return False
    message = update.effective_message
    if message is not None and getattr(message, "sender_chat", None) is not None:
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
    return re.sub(pattern, "", text, flags=re.IGNORECASE).strip(" \t\n,;:")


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


def _status_text(
    message_count: int,
    appointment_count: int,
    token_count: int,
    context_tokens: int,
) -> str:
    percent = round(token_count * 100 / context_tokens) if context_tokens else 0
    used = f"{token_count:,}".replace(",", ".")
    limit = f"{context_tokens:,}".replace(",", ".")
    parts = [
        f"Kontextbudget inkl. Antwort: {used}/{limit} Token ({percent} %)",
        f"Verlauf: {message_count} Nachrichten",
        f"Kalender: {appointment_count} Termine",
    ]
    return " · ".join(parts)


async def _deliver_result(message, text: str, status=None) -> None:
    chunks = _split_text(plain_telegram_text(text))
    if not chunks:
        if status is not None:
            await status.edit_text("Fertig.")
        return
    if status is not None:
        try:
            await status.edit_text(chunks[0])
            for chunk in chunks[1:]:
                await message.reply_text(chunk)
            return
        except Exception as exc:
            log.error("Statusnachricht konnte nicht ersetzt werden: %s", type(exc).__name__)
            try:
                await status.delete()
            except Exception:
                pass
    for chunk in chunks:
        await message.reply_text(chunk)


async def _error_with_status(message, status, text: str) -> None:
    if status is not None:
        try:
            await status.edit_text(text)
            return
        except Exception:
            pass
    await message.reply_text(text)


async def _handle_command(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    config: Config,
    manager: CalendarIntentManager,
) -> None:
    message = update.effective_message
    text = (message.text or "").strip()
    command = _command_for_me(text, context.bot.username or "")
    if command not in COMMANDS:
        return
    if command in ("/start", "/help"):
        await message.reply_text(manager.help_text)
    elif command == "/reset":
        manager.reset(_key(update))
        await message.reply_text(manager.reset_text)
    elif command == "/status":
        session = manager.get(_key(update))
        await message.reply_text(
            manager.status_prefix + _status_text(
                session.message_count, len(session.state.appointments),
                session.token_count, config.context_tokens,
            )
        )


async def _handle_text(
    update: Update,
    config: Config,
    manager: CalendarIntentManager,
    username: str,
    label: str,
    *,
    allow_status: bool,
    text_override: str | None = None,
):
    message = update.effective_message
    text = (text_override if text_override is not None else message.text or "").strip()
    if not text:
        return None, None
    if text_override is None and username:
        text = _strip_mention(text, username)
    if not text:
        return None, None
    key = _key(update)
    session = manager.get(key)
    await message.chat.send_action("typing")
    task = asyncio.create_task(
        asyncio.to_thread(
            session.send, text, _message_time(update, config), label
        )
    )
    status = None
    if allow_status:
        done, _ = await asyncio.wait({task}, timeout=SLOW_STATUS_SECONDS)
        if task not in done:
            try:
                status = await message.reply_text(SLOW_STATUS_TEXT)
            except Exception:
                status = None
    try:
        result = await task
    except ContextLimitError:
        await _error_with_status(
            message,
            status,
            "Die Nachricht ist für den aktuellen Kontext zu lang. Bitte kürze "
            "sie oder starte mit /reset ein neues Gespräch.",
        )
        return None, None
    except Exception as exc:
        log.error("Inferenz fehlgeschlagen: %s", type(exc).__name__)
        await _error_with_status(
            message,
            status,
            "Ich konnte gerade nicht antworten. Bitte versuch es noch einmal.",
        )
        return None, None
    if result.trimmed:
        await message.reply_text(
            "Hinweis: Ältere Beiträge wurden wegen der Kontextgrenze entfernt."
        )
    if result.truncated:
        await message.reply_text(
            "Hinweis: Die Antwort hat das Ausgabelimit erreicht und kann "
            "unvollständig sein."
        )
    return result, status


async def _handle_audio(
    update: Update,
    config: Config,
    manager: CalendarIntentManager,
    directory: UserDirectory,
    stt: SttManager | None,
) -> None:
    message = update.effective_message
    chat = update.effective_chat
    user = update.effective_user
    media = message.voice or message.audio
    if chat is None or user is None or media is None:
        return
    if stt is None:
        await message.reply_text("Sprachnachrichten sind nicht aktiviert.")
        return
    duration = int(getattr(media, "duration", 0) or 0)
    if duration > config.parakeet_max_seconds:
        await message.reply_text(
            f"Die Sprachnachricht ist zu lang (maximal "
            f"{config.parakeet_max_seconds} Sekunden)."
        )
        return
    size = int(getattr(media, "file_size", 0) or 0)
    if size > config.parakeet_max_bytes:
        await message.reply_text("Die Audiodatei ist zu groß.")
        return
    try:
        telegram_file = await media.get_file()
        data = bytes(await telegram_file.download_as_bytearray())
    except Exception as exc:
        log.error("Audio-Download fehlgeschlagen: %s", type(exc).__name__)
        await message.reply_text("Die Audiodatei konnte nicht geladen werden.")
        return
    if len(data) > config.parakeet_max_bytes:
        await message.reply_text("Die Audiodatei ist zu groß.")
        return
    suffix = ".ogg"
    file_path = getattr(telegram_file, "file_path", "") or ""
    if "." in file_path.rsplit("/", 1)[-1]:
        suffix = "." + file_path.rsplit(".", 1)[-1].lower()
    await message.chat.send_action("typing")
    try:
        transcript = await asyncio.to_thread(stt.transcribe_audio, data, suffix)
    except SttError as exc:
        log.error("STT fehlgeschlagen: %s", type(exc).__name__)
        await message.reply_text(str(exc))
        return
    except Exception as exc:
        log.error("STT unerwartet fehlgeschlagen: %s", type(exc).__name__)
        await message.reply_text("Die Sprachnachricht konnte nicht verarbeitet werden.")
        return
    if not transcript:
        await message.reply_text(
            "Ich habe nichts verstanden. Bitte sprich noch einmal deutlich."
        )
        return
    label = directory.label(user)
    result, status = await _handle_text(
        update,
        config,
        manager,
        "",
        label,
        allow_status=True,
        text_override=transcript,
    )
    if result is None:
        return
    await _deliver_result(message, result.text, status)


async def _on_update(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    config: Config,
    manager: CalendarIntentManager,
    directory: UserDirectory,
    stt: SttManager | None,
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
    text = message.text or ""
    if text.startswith("/"):
        await _handle_command(update, context, config, manager)
        return
    if message.voice or message.audio:
        await _handle_audio(update, config, manager, directory, stt)
        return
    if message.document:
        await message.reply_text("Dokumente werden noch nicht verarbeitet.")
        return
    if not text:
        return
    result, status = await _handle_text(
        update,
        config,
        manager,
        bot.username or "",
        directory.label(user),
        allow_status=chat.type == "private",
    )
    if result is None:
        return
    if chat.type in ("group", "supergroup"):
        if result.text:
            await _deliver_result(message, result.text, status)
        elif status is not None:
            await status.delete()
        return
    await _deliver_result(message, result.text, status)
