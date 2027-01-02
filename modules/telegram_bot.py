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
    MAX_TEXT as MAX_REMINDER_TEXT,
    OVERVIEW_PAGE_SIZE,
    ReminderDrafts,
    ReminderScheduler,
    callback_cancel,
    callback_delete,
    callback_delete_cancel,
    callback_delete_confirm,
    callback_edit,
    callback_list,
    callback_save,
    cancel_text,
    delete_preview_text,
    deleted_text,
    expired_text,
    failed_text,
    offer_text,
    overview_text,
    parse_callback,
    preview_text,
    success_text,
)
from modules.speakers import SpeakerRegistry
from modules.stt import SttError, SttManager
from modules.time_resolver import TimeResult

log = logging.getLogger("g4c_ctx.bot")

COMMANDS = {"/start", "/help", "/reset", "/status", "/debug", "/erinnerungen"}
MAX_MESSAGE = 3500
SLOW_STATUS_SECONDS = 1.0
SLOW_STATUS_TEXT = "Einen Moment…"
TIMEZONE = ZoneInfo("Europe/Berlin")
HELP_TEXT = (
    "Ich bin dein persönlicher Assistent. Schreib mir einfach natürlich.\n\n"
    "Bei einem klaren zukünftigen Zeitpunkt zeigt die App eine Vorschau mit "
    "«Noch nicht gespeichert». Erst ein Klick auf „🔔 Erinnern“ speichert.\n\n"
    "Mit „✏️ Text ändern“ kannst du den Erinnerungstext als Antwort auf die "
    "Botnachricht ersetzen.\n\n"
    "/erinnerungen zeigt offene Erinnerungen und erlaubt das Löschen.\n"
    "/status zeigt das Kontextbudget.\n"
    "/reset startet ein neues Gespräch; gespeicherte Erinnerungen bleiben.\n"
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


def _is_reply_to_bot(message, bot_id: int | None) -> bool:
    reply = getattr(message, "reply_to_message", None)
    sender = getattr(reply, "from_user", None) if reply is not None else None
    return bool(sender is not None and sender.id == bot_id)


def _is_addressed(update: Update, bot_id: int | None, username: str) -> bool:
    chat = update.effective_chat
    message = update.effective_message
    if chat is None or message is None:
        return False
    if chat.type == "private":
        return True
    text = message.text or ""
    if _is_reply_to_bot(message, bot_id):
        return True
    if _mentioned(text, username):
        return True
    if text.startswith("/"):
        head = text.split(maxsplit=1)[0]
        _, _, target = head.partition("@")
        return bool(target) and target.lower() == (username or "").lower()
    return False


def _thread_id(chat, message) -> int | None:
    if chat is None or message is None:
        return None
    if chat.type not in ("group", "supergroup"):
        return None
    if not getattr(chat, "is_forum", False):
        return None
    if not getattr(message, "is_topic_message", False):
        return None
    value = getattr(message, "message_thread_id", None)
    return int(value) if value is not None else None


def _key(update: Update) -> SessionKey:
    chat = update.effective_chat
    user = update.effective_user
    if chat is None or user is None:
        raise ValueError("Update ohne Chat oder Absender.")
    if chat.type == "private":
        return SessionKey(chat_id=user.id, user_id=user.id)
    return SessionKey(
        chat_id=chat.id,
        user_id=None,
        thread_id=_thread_id(chat, update.effective_message),
    )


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


def _split_text(text: str, limit: int = MAX_MESSAGE) -> list[str]:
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


def _speaker(update: Update, speakers: SpeakerRegistry) -> str | None:
    chat = update.effective_chat
    user = update.effective_user
    if chat is None or user is None or chat.type == "private":
        return None
    name = getattr(user, "full_name", None) or getattr(user, "username", "") or ""
    return speakers.label(chat.id, user.id, name)


def _short_label(text: str, limit: int = 30) -> str:
    clean = " ".join(str(text or "").split())
    if len(clean) <= limit:
        return clean
    return clean[: limit - 1].rstrip() + "…"


def _draft_markup(draft) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("🔔 Erinnern", callback_data=callback_save(draft.token)),
            InlineKeyboardButton("✏️ Text ändern", callback_data=callback_edit(draft.token)),
        ],
        [InlineKeyboardButton("Verwerfen", callback_data=callback_cancel(draft.token))],
    ])


def _overview_markup(rows, page: int, pages: int, user_id: int):
    keyboard = []
    for row in rows:
        if int(row["creator_id"]) != int(user_id):
            continue
        keyboard.append([
            InlineKeyboardButton(
                f"🗑 {_short_label(row['text'])}",
                callback_data=callback_delete(int(row["id"])),
            )
        ])
    navigation = []
    if page > 0:
        navigation.append(
            InlineKeyboardButton("◀️ Zurück", callback_data=callback_list(page - 1))
        )
    if page + 1 < pages:
        navigation.append(
            InlineKeyboardButton("Weiter ▶️", callback_data=callback_list(page + 1))
        )
    if navigation:
        keyboard.append(navigation)
    return InlineKeyboardMarkup(keyboard) if keyboard else None


async def _edit_callback_message(query, text: str, reply_markup=None) -> None:
    try:
        await query.edit_message_text(text, reply_markup=reply_markup)
    except Exception as exc:
        log.error("Telegram-Edit fehlgeschlagen: %s", type(exc).__name__)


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
    *,
    speaker: str | None = None,
) -> _Analysis:
    async def generate() -> tuple[TurnResult, float]:
        started = time.perf_counter()
        result = await asyncio.to_thread(manager.send, key, text, speaker=speaker)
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
    if len(analysis.input_text.strip()) > MAX_REMINDER_TEXT:
        return "nein (Eingabe zu lang)"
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
    base = result.text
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
        base = f"{base}\n\n{debug_block}"

    chat = update.effective_chat
    user = update.effective_user
    draft = None
    if offer_reason == "ja":
        try:
            draft = drafts.create(
                chat_id=chat.id,
                user_id=user.id,
                message_thread_id=_thread_id(chat, message),
                source_message_id=message.message_id,
                text=analysis.input_text,
                due_utc=analysis.time.result.due_utc,
                answer_text=base,
                now=now,
            )
        except (ValueError, AttributeError):
            offer_reason = "nein (Zeitpunkt vergangen oder Text ungültig)"

    if draft is None:
        await _deliver_result(message, base, status)
        return

    group = chat.id < 0
    markup = _draft_markup(draft)
    combined = offer_text(draft, group=group)
    try:
        if len(combined) <= MAX_MESSAGE:
            sent = await _deliver_result(message, combined, status, reply_markup=markup)
        else:
            await _deliver_result(message, base, status)
            sent = await message.reply_text(
                preview_text(draft, group=group),
                reply_markup=markup,
            )
    except Exception:
        drafts.remove(draft.token)
        raise
    message_id = getattr(sent, "message_id", None)
    if message_id is None:
        drafts.remove(draft.token)
    else:
        drafts.attach_offer(draft.token, message_id)


async def _handle_reminders(
    update: Update,
    config: Config,
    store: ReminderStore,
    speakers: SpeakerRegistry,
) -> None:
    message = update.effective_message
    chat = update.effective_chat
    user = update.effective_user
    if message is None or chat is None or user is None:
        return
    text, markup = _overview_payload(
        store, speakers, chat, user, _thread_id(chat, message), 0
    )
    await message.reply_text(text, reply_markup=markup)


def _overview_payload(store, speakers, chat, user, thread_id, page):
    total = store.count_open_for(chat.id, thread_id)
    pages = max(1, (total + OVERVIEW_PAGE_SIZE - 1) // OVERVIEW_PAGE_SIZE)
    page = min(max(0, int(page)), pages - 1)
    rows = store.list_open(
        chat.id,
        thread_id,
        limit=OVERVIEW_PAGE_SIZE,
        offset=page * OVERVIEW_PAGE_SIZE,
    )
    labels = speakers.labels(chat.id) if chat.type != "private" else {}
    now = datetime.now(timezone.utc)
    text = overview_text(
        rows,
        now=now,
        group=chat.type != "private",
        creator_labels=labels,
        page=page + 1,
        total=total,
    )
    return text, _overview_markup(rows, page, pages, user.id)


async def _handle_command(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    config: Config,
    manager: ChatManager,
    drafts: ReminderDrafts,
    store: ReminderStore,
    speakers: SpeakerRegistry,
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
        drafts.remove_for(key.chat_id, update.effective_user.id, key.thread_id)
        await message.reply_text(
            "Neues Gespräch gestartet. Gespeicherte Erinnerungen bleiben erhalten."
        )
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
    elif command == "/erinnerungen":
        await _handle_reminders(update, config, store, speakers)


async def _handle_edit_reply(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    drafts: ReminderDrafts,
) -> bool:
    message = update.effective_message
    chat = update.effective_chat
    user = update.effective_user
    if message is None or chat is None or user is None:
        return False
    if message.voice or message.audio or message.document:
        return False
    if not message.reply_to_message or not (message.text or "").strip():
        return False
    reply_to = getattr(message.reply_to_message, "message_id", None)
    if reply_to is None:
        return False
    draft = drafts.find_editing(
        chat_id=chat.id,
        user_id=user.id,
        message_thread_id=_thread_id(chat, message),
        reply_to_message_id=reply_to,
    )
    if draft is None:
        return False
    updated = drafts.update_text(draft.token, message.text)
    if updated is None:
        await message.reply_text(
            f"Der Text ist leer oder zu lang (maximal {MAX_REMINDER_TEXT} Zeichen)."
        )
        return True
    group = chat.id < 0
    preview = preview_text(updated, group=group)
    try:
        await message.reply_to_message.edit_text(
            preview,
            reply_markup=_draft_markup(updated),
        )
    except Exception as exc:
        log.error("Textvorschau konnte nicht aktualisiert werden: %s", type(exc).__name__)
        try:
            sent = await message.reply_text(
                preview,
                reply_markup=_draft_markup(updated),
            )
        except Exception:
            drafts.remove(updated.token)
            return True
        drafts.attach_offer(updated.token, sent.message_id)
    return True


async def _handle_text(
    update: Update,
    manager: ChatManager,
    stt: SttManager | None,
    duckling: DucklingClient,
    drafts: ReminderDrafts,
    username: str,
    speakers: SpeakerRegistry,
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
    speaker = _speaker(update, speakers)
    await message.chat.send_action("typing")
    debug = _debug_enabled(update)

    async def work():
        return await _analyze(
            manager, key, text, duckling, reference, speaker=speaker
        )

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
    speakers: SpeakerRegistry,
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
    speaker = _speaker(update, speakers)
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
        analysis = await _analyze(
            manager, key, transcript, duckling, reference, speaker=speaker
        )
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


async def _handle_confirm(
    query,
    draft,
    store: ReminderStore,
    drafts: ReminderDrafts,
) -> None:
    claimed = drafts.claim_confirm(draft.token)
    if claimed is None:
        return
    try:
        reminder_id = store.add(claimed)
    except Exception as exc:
        drafts.release_confirm(claimed.token)
        log.error("Erinnerung speichern fehlgeschlagen: %s", type(exc).__name__)
        await _edit_callback_message(
            query, failed_text() + "\n\n" + preview_text(claimed, group=claimed.chat_id < 0),
            reply_markup=_draft_markup(claimed),
        )
        return
    if reminder_id is None:
        finder = getattr(store, "find_by_token", None)
        existing = finder(claimed.token) if callable(finder) else None
        drafts.remove(claimed.token)
        if existing is not None:
            await _edit_callback_message(
                query,
                "Erinnerung ist bereits gespeichert. Es wurde kein neuer Eintrag angelegt.",
            )
        else:
            await _edit_callback_message(query, failed_text())
        return
    drafts.remove(claimed.token)
    await _edit_callback_message(
        query,
        success_text(claimed.due_utc, claimed.text, group=claimed.chat_id < 0),
    )


async def _handle_delete(
    query,
    context: ContextTypes.DEFAULT_TYPE,
    store: ReminderStore,
    action: str,
    reminder_id: int,
    chat,
    user,
    thread_id: int | None,
) -> None:
    row = store.get(reminder_id)
    if row is None:
        await _edit_callback_message(query, "Erinnerung nicht mehr vorhanden.")
        return
    if (
        int(row["chat_id"]) != chat.id
        or row["message_thread_id"] != thread_id
        or int(row["creator_id"]) != user.id
        or row["sent_at"] is not None
        or row["failed_at"] is not None
    ):
        return
    if action == "delete_cancel":
        await _edit_callback_message(query, "Löschen abgebrochen.")
        return
    if action == "delete":
        markup = InlineKeyboardMarkup([
            [
                InlineKeyboardButton(
                    "Löschen bestätigen", callback_data=callback_delete_confirm(reminder_id)
                ),
                InlineKeyboardButton(
                    "Abbrechen", callback_data=callback_delete_cancel(reminder_id)
                ),
            ]
        ])
        await _edit_callback_message(
            query,
            delete_preview_text(row, group=chat.id < 0),
            reply_markup=markup,
        )
        return
    if action != "delete_confirm":
        return
    scheduler = None
    bot_data = getattr(context, "bot_data", None)
    if isinstance(bot_data, dict):
        scheduler = bot_data.get("reminder_scheduler")
    if scheduler is not None:
        deleted = await scheduler.delete_reminder(
            reminder_id, chat.id, user.id, thread_id
        )
    else:
        deleted = store.delete_for(reminder_id, chat.id, user.id, thread_id)
    if deleted:
        await _edit_callback_message(query, deleted_text())
        return
    current = store.get(reminder_id)
    if current is None:
        message = "Erinnerung war bereits gelöscht."
    elif current["sent_at"] is not None:
        message = "Erinnerung wurde bereits zugestellt und kann nicht mehr gelöscht werden."
    elif current["failed_at"] is not None:
        message = "Erinnerung ist fehlgeschlagen und kann nicht gelöscht werden."
    else:
        message = "Erinnerung konnte nicht gelöscht werden."
    await _edit_callback_message(query, message)


async def _on_callback(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    config: Config,
    store: ReminderStore,
    drafts: ReminderDrafts,
    speakers: SpeakerRegistry | None = None,
) -> None:
    query = update.callback_query
    if query is None:
        return
    parsed = parse_callback(query.data)
    message = query.message
    chat = update.effective_chat
    user = query.from_user
    if (
        not _is_allowed(update, config)
        or user is None or user.id != update.effective_user.id
        or user.is_bot or getattr(user, "is_anonymous", False)
        or message is None or chat is None or parsed is None
    ):
        try:
            await query.answer()
        except Exception:
            pass
        return

    action, value = parsed
    thread_id = _thread_id(chat, message)
    # Callback data alone is not proof that this button was offered.
    markup = getattr(message, "reply_markup", None)
    offered = any(
        button.callback_data == query.data
        for row in getattr(markup, "inline_keyboard", ())
        for button in row
    )
    draft_action = action in {"save", "edit", "cancel"}
    draft = drafts.get(value) if draft_action else None
    stale = not offered or action == "legacy" or (draft_action and draft is None)
    try:
        # A stale click must never replace a newer preview or a save receipt.
        await query.answer(text=expired_text() if stale else None)
    except Exception:
        return
    if stale:
        return
    if action == "list":
        text, markup = _overview_payload(
            store, speakers or SpeakerRegistry(), chat, user, thread_id, int(value)
        )
        await _edit_callback_message(query, text, reply_markup=markup)
        return
    if action in {"delete", "delete_confirm", "delete_cancel"}:
        await _handle_delete(
            query, context, store, action, int(value), chat, user, thread_id
        )
        return
    if (
        draft is None or draft.status != "offered"
        or draft.chat_id != chat.id
        or draft.user_id != user.id
        or draft.message_thread_id != thread_id
        or draft.offer_message_id != message.message_id
    ):
        return
    if action == "cancel":
        drafts.remove(value)
        await _edit_callback_message(query, cancel_text())
    elif action == "edit":
        editing = drafts.mark_editing(value)
        if editing is None:
            return
        await _edit_callback_message(
            query,
            preview_text(editing, group=chat.id < 0)
            + "\n\nSende den neuen Erinnerungstext als Antwort auf diese Nachricht.",
        )
    elif action == "save":
        await _handle_confirm(query, draft, store, drafts)


async def _on_update(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    config: Config,
    manager: ChatManager,
    stt: SttManager | None,
    duckling: DucklingClient,
    drafts: ReminderDrafts,
    store: ReminderStore | None = None,
    speakers: SpeakerRegistry | None = None,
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
    speakers = speakers or SpeakerRegistry()
    text = message.text or ""
    if text.startswith("/"):
        await _handle_command(
            update, context, config, manager, drafts, store, speakers
        )
        return
    if await _handle_edit_reply(update, context, drafts):
        return
    if message.voice or message.audio:
        if chat.type != "private" and not _is_reply_to_bot(message, bot.id):
            return
        await _handle_audio(update, config, manager, stt, duckling, drafts, speakers)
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
        speakers,
    )


def run_bot(
    config: Config,
    manager: ChatManager,
    stt: SttManager | None,
    duckling: DucklingClient,
    store: ReminderStore,
    drafts: ReminderDrafts,
) -> None:
    speakers = SpeakerRegistry()

    async def handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
        await _on_update(
            update, context, config, manager, stt, duckling, drafts, store, speakers
        )

    async def callback_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
        await _on_callback(update, context, config, store, drafts, speakers)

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
