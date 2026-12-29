"""Telegram transport, permissions, commands and the natural chat path."""
from __future__ import annotations

import asyncio
import logging
import re

from telegram import Update
from telegram.ext import Application, ContextTypes, MessageHandler, filters

from modules.config import Config
from modules.context import ChatManager, ContextLimitError, SessionKey, TurnResult
from modules.stt import SttError, SttManager

log = logging.getLogger("g4c_ctx.bot")

COMMANDS = {"/start", "/help", "/reset", "/status"}
MAX_TEXT = 3500
SLOW_STATUS_SECONDS = 1.0
SLOW_STATUS_TEXT = "Einen Moment…"
HELP_TEXT = (
    "Ich bin dein persönlicher Assistent. Schreib mir einfach natürlich.\n\n"
    "/status zeigt das Kontextbudget.\n"
    "/reset startet ein neues Gespräch."
)


class _VoiceError(RuntimeError):
    pass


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


def _status_text(
    message_count: int,
    token_count: int,
    context_tokens: int,
) -> str:
    percent = round(token_count * 100 / context_tokens) if context_tokens else 0
    used = f"{token_count:,}".replace(",", ".")
    limit = f"{context_tokens:,}".replace(",", ".")
    return (
        f"Kontextbudget inkl. Antwort: {used}/{limit} Token ({percent} %) · "
        f"Verlauf: {message_count} Nachrichten"
    )


async def _deliver_result(message, text: str, status=None) -> None:
    chunks = _split_text(text)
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


async def _with_placeholder(message, work) -> tuple[object | None, object | None, Exception | None]:
    task = asyncio.create_task(work)
    done, _ = await asyncio.wait({task}, timeout=SLOW_STATUS_SECONDS)
    status = None
    if task not in done:
        try:
            status = await message.reply_text(SLOW_STATUS_TEXT)
        except Exception:
            status = None
    try:
        return await task, status, None
    except Exception as exc:
        return None, status, exc


async def _deliver_turn(message, result: TurnResult, status) -> None:
    if result.trimmed:
        await message.reply_text(
            "Hinweis: Ältere Beiträge wurden wegen der Kontextgrenze entfernt."
        )
    if result.truncated:
        await message.reply_text(
            "Hinweis: Die Antwort hat das Ausgabelimit erreicht und kann "
            "unvollständig sein."
        )
    await _deliver_result(message, result.text, status)


async def _handle_command(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    config: Config,
    manager: ChatManager,
) -> None:
    message = update.effective_message
    text = (message.text or "").strip()
    command = _command_for_me(text, context.bot.username or "")
    if command not in COMMANDS:
        return
    if command in ("/start", "/help"):
        await message.reply_text(HELP_TEXT)
    elif command == "/reset":
        manager.reset(_key(update))
        await message.reply_text("Neues Gespräch gestartet.")
    elif command == "/status":
        token_count, message_count = manager.status(_key(update))
        await message.reply_text(
            _status_text(message_count, token_count, config.context_tokens)
        )


async def _handle_text(
    update: Update,
    config: Config,
    manager: ChatManager,
    username: str,
    *,
    text_override: str | None = None,
) -> None:
    message = update.effective_message
    text = (text_override if text_override is not None else message.text or "").strip()
    if not text:
        return
    if text_override is None and username:
        text = _strip_mention(text, username)
    if not text:
        return
    key = _key(update)
    await message.chat.send_action("typing")

    async def work():
        return await asyncio.to_thread(manager.send, key, text)

    result, status, error = await _with_placeholder(message, work())
    if error is not None:
        if isinstance(error, ContextLimitError):
            await _error_with_status(
                message,
                status,
                "Die Nachricht ist für den aktuellen Kontext zu lang. Bitte kürze "
                "sie oder starte mit /reset ein neues Gespräch.",
            )
        else:
            log.error("Inferenz fehlgeschlagen: %s", type(error).__name__)
            await _error_with_status(
                message,
                status,
                "Ich konnte gerade nicht antworten. Bitte versuch es noch einmal.",
            )
        return
    await _deliver_turn(message, result, status)


async def _handle_audio(
    update: Update,
    config: Config,
    manager: ChatManager,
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
    await message.chat.send_action("typing")

    async def work() -> TurnResult:
        try:
            telegram_file = await media.get_file()
            data = bytes(await telegram_file.download_as_bytearray())
        except Exception as exc:
            raise _VoiceError("Die Audiodatei konnte nicht geladen werden.") from exc
        if len(data) > config.parakeet_max_bytes:
            raise _VoiceError("Die Audiodatei ist zu groß.")
        suffix = ".ogg"
        file_path = getattr(telegram_file, "file_path", "") or ""
        if "." in file_path.rsplit("/", 1)[-1]:
            suffix = "." + file_path.rsplit(".", 1)[-1].lower()
        try:
            transcript = await asyncio.to_thread(stt.transcribe_audio, data, suffix)
        except SttError as exc:
            raise _VoiceError(str(exc)) from exc
        except Exception as exc:
            raise _VoiceError("Die Sprachnachricht konnte nicht verarbeitet werden.") from exc
        if not transcript:
            raise _VoiceError("Ich habe nichts verstanden. Bitte sprich noch einmal deutlich.")
        return await asyncio.to_thread(manager.send, _key(update), transcript)

    result, status, error = await _with_placeholder(message, work())
    if error is not None:
        if isinstance(error, _VoiceError):
            await _error_with_status(message, status, str(error))
        elif isinstance(error, ContextLimitError):
            await _error_with_status(
                message,
                status,
                "Die Nachricht ist für den aktuellen Kontext zu lang. Bitte kürze "
                "sie oder starte mit /reset ein neues Gespräch.",
            )
        else:
            log.error("Sprachverarbeitung fehlgeschlagen: %s", type(error).__name__)
            await _error_with_status(
                message,
                status,
                "Die Sprachnachricht konnte nicht verarbeitet werden.",
            )
        return
    await _deliver_turn(message, result, status)


async def _on_update(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    config: Config,
    manager: ChatManager,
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
        await _handle_audio(update, config, manager, stt)
        return
    if message.document:
        await message.reply_text("Dokumente werden noch nicht verarbeitet.")
        return
    if not text:
        return
    await _handle_text(update, config, manager, bot.username or "")


def run_bot(config: Config, manager: ChatManager, stt: SttManager | None) -> None:
    async def handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
        await _on_update(update, context, config, manager, stt)

    application = Application.builder().token(config.telegram_token).build()
    application.add_handler(MessageHandler(filters.ALL, handler))
    log.info("Chat-Dienst gestartet")
    application.run_polling(drop_pending_updates=True)
