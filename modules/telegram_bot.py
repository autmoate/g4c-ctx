"""Telegram transport, permissions, commands and the natural chat path."""
from __future__ import annotations

import asyncio
import logging
import re
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from modules.config import Config
from modules.context import ChatManager, ContextLimitError, SessionKey, TurnResult
from modules.diagnostics import DebugInfo, debug_text
from modules.duckling import DucklingClient, TimeAnalysis
from modules.reminder_store import ReminderStore
from modules.reminders import (
    ReminderDrafts,
    ReminderScheduler,
    callback_cancel,
    callback_confirm,
    callback_create,
    cancel_text,
    offer_label,
    parse_callback,
    preview_text,
    success_text,
)
from modules.stt import SttError, SttManager
from modules.time_resolver import TimeResult

log = logging.getLogger("g4c_ctx.bot")

COMMANDS = {"/start", "/help", "/reset", "/status", "/debug"}
MAX_TEXT = 3500
SLOW_STATUS_SECONDS = 1.0
SLOW_STATUS_TEXT = "Einen Moment…"
TIMEZONE = ZoneInfo("Europe/Berlin")
HELP_TEXT = (
    "Ich bin dein persönlicher Assistent. Schreib mir einfach natürlich.\n\n"
    "Nur ausdrücklich bestätigte Erinnerungen werden gespeichert.\n\n"
    "/status zeigt das Kontextbudget.\n"
    "/reset startet ein neues Gespräch.\n"
    "/debug schaltet die kompakte Zeitdiagnose ein oder aus."
)
STATUS_LABELS = {
    "missing": "Zeit fehlt",
    "incomplete": "Zeit unvollständig",
    "ambiguous": "Zeit mehrdeutig",
    "invalid": "Zeit ungültig",
    "error": "Zeitfehler",
}
_DEBUG_USERS: set[tuple[int, int]] = set()


class _VoiceError(RuntimeError):
    pass


@dataclass
class _Analysis:
    input_text: str
    gemma: TurnResult | None
    gemma_seconds: float | None
    gemma_error: Exception | None
    time: TimeAnalysis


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
    reply = message.reply_to_message
    if reply and reply.from_user and reply.from_user.id == bot_id:
        return True
    if _mentioned(text, username):
        return True
    if text.startswith("/"):
        head = text.split(maxsplit=1)[0]
        _, _, target = head.partition("@")
        return bool(target) and target.lower() == (username or "").lower()
    return False


def _key(update: Update) -> SessionKey:
    chat = update.effective_chat
    user = update.effective_user
    if chat is None or user is None:
        raise ValueError("Update ohne Chat oder Absender.")
    if chat.type == "private":
        return SessionKey(chat_id=user.id, user_id=user.id)
    return SessionKey(chat_id=chat.id, user_id=None)


def _debug_key(update: Update) -> tuple[int, int] | None:
    chat = update.effective_chat
    user = update.effective_user
    if chat is None or user is None:
        return None
    return (chat.id, user.id)


def _debug_enabled(update: Update) -> bool:
    key = _debug_key(update)
    return key is not None and key in _DEBUG_USERS


def _message_time(message) -> datetime:
    value = getattr(message, "date", None)
    if isinstance(value, datetime):
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value
    return datetime.now(timezone.utc)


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


async def _deliver_result(message, text: str, status=None, reply_markup=None):
    chunks = _split_text(text)
    if not chunks:
        if status is not None:
            return await status.edit_text("Fertig.")
        return None
    if status is not None:
        try:
            sent = await status.edit_text(chunks[0], reply_markup=reply_markup)
            for chunk in chunks[1:]:
                await message.reply_text(chunk)
            return sent
        except Exception as exc:
            log.error("Statusnachricht konnte nicht ersetzt werden: %s", type(exc).__name__)
            try:
                await status.delete()
            except Exception:
                pass
    sent = None
    for index, chunk in enumerate(chunks):
        sent = await message.reply_text(
            chunk,
            reply_markup=reply_markup if index == 0 else None,
        )
    return sent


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


async def _analyze(
    manager: ChatManager,
    key: SessionKey,
    text: str,
    duckling: DucklingClient,
    reference: datetime,
) -> _Analysis:
    async def generate() -> tuple[TurnResult, float]:
        started = time.perf_counter()
        result = await asyncio.to_thread(manager.send, key, text)
        return result, time.perf_counter() - started

    gemma_task = asyncio.create_task(generate())
    duckling_task = asyncio.create_task(
        asyncio.to_thread(duckling.analyze, text, reference, TIMEZONE)
    )
    gemma, time_value = await asyncio.gather(
        gemma_task,
        duckling_task,
        return_exceptions=True,
    )

    if isinstance(gemma, BaseException):
        gemma_result = None
        gemma_seconds = None
        gemma_error: Exception | None = (
            gemma if isinstance(gemma, Exception) else RuntimeError(type(gemma).__name__)
        )
    else:
        gemma_result, gemma_seconds = gemma
        gemma_error = None

    if isinstance(time_value, BaseException):
        time_analysis = TimeAnalysis(
            TimeResult("error", reason="Zeitanalyse fehlgeschlagen"),
            0.0,
            error=type(time_value).__name__,
        )
    else:
        time_analysis = time_value

    return _Analysis(
        input_text=text,
        gemma=gemma_result,
        gemma_seconds=gemma_seconds,
        gemma_error=gemma_error,
        time=time_analysis,
    )


def _offer_reason(analysis: _Analysis, now: datetime) -> str:
    result = analysis.time.result
    if analysis.time.error:
        return f"nein ({STATUS_LABELS.get('error')})"
    if result.status != "resolved":
        return f"nein ({STATUS_LABELS.get(result.status, result.status)})"
    if result.due_utc is None:
        return "nein (kein Zeitpunkt)"
    if result.due_utc <= now:
        return "nein (Zeitpunkt vergangen)"
    if not any(
        isinstance(item, dict) and item.get("dim") == "time"
        for item in result.candidates
    ):
        return "nein (kein Zeitpunkt)"
    if not analysis.input_text.strip():
        return "nein (keine Eingabe)"
    return "ja"


async def _deliver_analysis(
    update: Update,
    message,
    analysis: _Analysis,
    status,
    drafts: ReminderDrafts,
    *,
    debug: bool,
    stt_seconds: float | None = None,
    transcript: str | None = None,
) -> None:
    if analysis.gemma is None:
        error = analysis.gemma_error or RuntimeError("generation failed")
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

    result = analysis.gemma
    if result.trimmed:
        await message.reply_text(
            "Hinweis: Ältere Beiträge wurden wegen der Kontextgrenze entfernt."
        )
    if result.truncated:
        await message.reply_text(
            "Hinweis: Die Antwort hat das Ausgabelimit erreicht und kann "
            "unvollständig sein."
        )

    now = datetime.now(timezone.utc)
    offer_reason = _offer_reason(analysis, now)
    draft = None
    reply_markup = None
    if offer_reason == "ja":
        chat = update.effective_chat
        user = update.effective_user
        try:
            draft = drafts.create(
                chat_id=chat.id,
                user_id=user.id,
                message_thread_id=getattr(message, "message_thread_id", None),
                source_message_id=message.message_id,
                text=analysis.input_text,
                due_utc=analysis.time.result.due_utc,
                now=now,
            )
        except (ValueError, AttributeError):
            offer_reason = "nein (Zeitpunkt vergangen)"
        else:
            reply_markup = InlineKeyboardMarkup([[
                InlineKeyboardButton(
                    offer_label(draft.due_utc, now),
                    callback_data=callback_create(draft.token),
                )
            ]])

    extra = result.text
    if debug:
        debug_block = debug_text(
            DebugInfo(
                time=analysis.time,
                gemma_seconds=analysis.gemma_seconds,
                stt_seconds=stt_seconds,
                transcript=transcript,
                offer_reason=offer_reason,
            )
        )
        extra = f"{extra}\n\n{debug_block}"
    try:
        sent = await _deliver_result(message, extra, status, reply_markup=reply_markup)
    except Exception:
        if draft is not None:
            drafts.remove(draft.token)
        raise
    if draft is not None:
        message_id = getattr(sent, "message_id", None)
        if message_id is None:
            drafts.remove(draft.token)
        else:
            drafts.attach_offer(draft.token, message_id)


async def _handle_command(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    config: Config,
    manager: ChatManager,
    drafts: ReminderDrafts,
) -> None:
    message = update.effective_message
    text = (message.text or "").strip()
    command = _command_for_me(text, context.bot.username or "")
    if command not in COMMANDS:
        return
    if command in ("/start", "/help"):
        await message.reply_text(HELP_TEXT)
    elif command == "/reset":
        key = _key(update)
        manager.reset(key)
        drafts.remove_for(key.chat_id, update.effective_user.id)
        await message.reply_text("Neues Gespräch gestartet.")
    elif command == "/status":
        token_count, message_count = manager.status(_key(update))
        await message.reply_text(
            _status_text(message_count, token_count, config.context_tokens)
        )
    elif command == "/debug":
        key = _debug_key(update)
        if key is None:
            return
        if key in _DEBUG_USERS:
            _DEBUG_USERS.remove(key)
            await message.reply_text("Zeitdiagnose ausgeschaltet.")
        else:
            _DEBUG_USERS.add(key)
            await message.reply_text("Zeitdiagnose eingeschaltet.")


async def _handle_text(
    update: Update,
    manager: ChatManager,
    stt: SttManager | None,
    duckling: DucklingClient,
    drafts: ReminderDrafts,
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
    reference = _message_time(message)
    await message.chat.send_action("typing")
    debug = _debug_enabled(update)

    async def work():
        return await _analyze(manager, key, text, duckling, reference)

    analysis, status, error = await _with_placeholder(message, work())
    if error is not None:
        log.error("Verarbeitung fehlgeschlagen: %s", type(error).__name__)
        await _error_with_status(
            message,
            status,
            "Ich konnte gerade nicht antworten. Bitte versuch es noch einmal.",
        )
        return
    await _deliver_analysis(
        update, message, analysis, status, drafts, debug=debug
    )


async def _handle_audio(
    update: Update,
    config: Config,
    manager: ChatManager,
    stt: SttManager | None,
    duckling: DucklingClient,
    drafts: ReminderDrafts,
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
    key = _key(update)
    reference = _message_time(message)
    await message.chat.send_action("typing")
    debug = _debug_enabled(update)

    async def work():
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
        started = time.perf_counter()
        try:
            transcript = await asyncio.to_thread(stt.transcribe_audio, data, suffix)
        except SttError as exc:
            raise _VoiceError(str(exc)) from exc
        except Exception as exc:
            raise _VoiceError("Die Sprachnachricht konnte nicht verarbeitet werden.") from exc
        stt_seconds = time.perf_counter() - started
        if not transcript:
            raise _VoiceError("Ich habe nichts verstanden. Bitte sprich noch einmal deutlich.")
        analysis = await _analyze(manager, key, transcript, duckling, reference)
        return analysis, transcript, stt_seconds

    outcome, status, error = await _with_placeholder(message, work())
    if error is not None:
        if isinstance(error, _VoiceError):
            await _error_with_status(message, status, str(error))
        else:
            log.error("Sprachverarbeitung fehlgeschlagen: %s", type(error).__name__)
            await _error_with_status(
                message,
                status,
                "Die Sprachnachricht konnte nicht verarbeitet werden.",
            )
        return
    analysis, transcript, stt_seconds = outcome
    await _deliver_analysis(
        update,
        message,
        analysis,
        status,
        drafts,
        debug=debug,
        stt_seconds=stt_seconds,
        transcript=transcript,
    )


async def _on_callback(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    config: Config,
    store: ReminderStore,
    drafts: ReminderDrafts,
) -> None:
    query = update.callback_query
    if query is None:
        return
    try:
        await query.answer()
    except Exception:
        return
    if not _is_allowed(update, config):
        return
    parsed = parse_callback(query.data or "")
    if parsed is None:
        return
    action, token = parsed
    message = query.message
    chat = update.effective_chat
    user = query.from_user
    if message is None or chat is None or user is None:
        return
    draft = drafts.get(token)
    if draft is None:
        return
    if (
        draft.chat_id != chat.id
        or draft.user_id != user.id
        or draft.offer_message_id != message.message_id
    ):
        return
    now = datetime.now(timezone.utc)
    if action == "create":
        draft = drafts.mark_previewed(token, now)
        if draft is None or draft.status != "previewed":
            return
        markup = InlineKeyboardMarkup([[
            InlineKeyboardButton(
                "✅ Bestätigen", callback_data=callback_confirm(token)
            ),
            InlineKeyboardButton(
                "Verwerfen", callback_data=callback_cancel(token)
            ),
        ]])
        try:
            await query.edit_message_text(
                preview_text(draft, group=chat.id < 0),
                reply_markup=markup,
            )
        except Exception as exc:
            log.error("Vorschau-Edit fehlgeschlagen: %s", type(exc).__name__)
    elif action == "cancel":
        drafts.remove(token)
        try:
            await query.edit_message_text(cancel_text(), reply_markup=None)
        except Exception as exc:
            log.error("Verwerfen-Edit fehlgeschlagen: %s", type(exc).__name__)
    elif action == "confirm":
        claimed = drafts.claim_confirm(token, now)
        if claimed is None:
            return
        try:
            store.add(claimed, now=now)
        except Exception as exc:
            drafts.release_confirm(token)
            log.error("Erinnerung speichern fehlgeschlagen: %s", type(exc).__name__)
            try:
                await query.edit_message_text(
                    "Speichern fehlgeschlagen. Bitte versuche es erneut.",
                    reply_markup=None,
                )
            except Exception:
                pass
            return
        drafts.remove(token)
        try:
            await query.edit_message_text(
                success_text(claimed.due_utc, group=chat.id < 0),
                reply_markup=None,
            )
        except Exception as exc:
            log.error("Bestätigungs-Edit fehlgeschlagen: %s", type(exc).__name__)


async def _on_update(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    config: Config,
    manager: ChatManager,
    stt: SttManager | None,
    duckling: DucklingClient,
    drafts: ReminderDrafts,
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
        await _handle_command(update, context, config, manager, drafts)
        return
    if message.voice or message.audio:
        await _handle_audio(update, config, manager, stt, duckling, drafts)
        return
    if message.document:
        await message.reply_text("Dokumente werden noch nicht verarbeitet.")
        return
    if not text:
        return
    await _handle_text(
        update,
        manager,
        stt,
        duckling,
        drafts,
        bot.username or "",
    )


def run_bot(
    config: Config,
    manager: ChatManager,
    stt: SttManager | None,
    duckling: DucklingClient,
    store: ReminderStore,
    drafts: ReminderDrafts,
) -> None:
    async def handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
        await _on_update(update, context, config, manager, stt, duckling, drafts)

    async def callback_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
        await _on_callback(update, context, config, store, drafts)

    async def post_init(application: Application):
        scheduler = ReminderScheduler(application.bot, store, config)
        application.bot_data["reminder_scheduler"] = scheduler
        application.bot_data["reminder_task"] = asyncio.create_task(scheduler.run())
        log.info("Erinnerungs-Scheduler gestartet")

    async def post_shutdown(application: Application):
        scheduler = application.bot_data.pop("reminder_scheduler", None)
        task = application.bot_data.pop("reminder_task", None)
        if scheduler is not None:
            scheduler.stop()
        if task is not None:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    application = (
        Application.builder()
        .token(config.telegram_token)
        .post_init(post_init)
        .post_shutdown(post_shutdown)
        .build()
    )
    application.add_handler(MessageHandler(filters.ALL, handler))
    application.add_handler(CallbackQueryHandler(callback_handler, pattern=r"^r:"))
    log.info("Chat-Dienst gestartet")
    application.run_polling(drop_pending_updates=True)
