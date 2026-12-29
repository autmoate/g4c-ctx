"""Telegram timer transport, inline controls and due delivery."""
from __future__ import annotations

import asyncio
import contextlib
import logging
import secrets
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone as dt_timezone

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from modules.config import Config
from modules.dialog import DialogManager, DialogReply
from modules.duckling import DucklingClient
from modules.gemma import GemmaEngine
from modules.stt import SttError, SttManager
from modules.telegram_bot import (
    _command_for_me,
    _is_addressed,
    _is_allowed,
    _message_time,
    _split_text,
    _strip_mention,
)
from modules.timer_core import (
    Draft,
    TimerCore,
    TimerCoreError,
    TimerDraftError,
    TimerPermissionError,
)
from modules.timer_time import (
    WEEKDAYS,
    TimerTimeError,
    format_stamp,
    local_day_bounds,
    parse_date,
    parse_time,
    relative_due,
)
from modules.timers_store import Timer, TimerStore
from modules.users import UserDirectory

log = logging.getLogger("g4c_ctx.timer_bot")

COMMANDS = {"/start", "/help", "/status", "/liste", "/reset"}
POLL_SECONDS = 15
MAX_SEND_ATTEMPTS = 5
MAX_RETRY_SECONDS = 300
DRAFT_SECONDS = 600
EDIT_SECONDS = 600
DELETE_SECONDS = 300
LIST_LIMIT = 40
MAX_LIST_BUTTONS = 20
MAX_DISPLAY = 3800


@dataclass(frozen=True)
class _Manual:
    kind: str
    ref: str
    chat_id: int
    user_id: int
    prompt_message_id: int
    expires_at: datetime


@dataclass(frozen=True)
class _Edit:
    token: str
    chat_id: int
    user_id: int
    timer_id: int
    text: str
    old_due: datetime
    new_due: datetime | None
    expires_at: datetime


@dataclass(frozen=True)
class _Delete:
    token: str
    chat_id: int
    user_id: int
    timer_id: int
    text: str
    due_at: datetime
    expires_at: datetime


def _buttons(*rows: list[tuple[str, str]]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [InlineKeyboardButton(label, callback_data=data) for label, data in row]
            for row in rows
            if row
        ]
    )


def _draft_text(draft: Draft, tz) -> str:
    content = draft.text
    if len(content) > MAX_DISPLAY:
        content = content[:MAX_DISPLAY] + "\n…"
    lines = ["⏱ Timer erstellen", content, ""]
    if draft.has_time:
        local = draft.due_at.astimezone(tz)
        lines.append(
            f"🕐 {WEEKDAYS[local.weekday()]}, {local:%d.%m.%Y}, "
            f"{local:%H:%M} Uhr"
        )
    else:
        lines.append("🕐 Zeit wählen")
    return "\n".join(lines)


def _draft_keyboard(draft: Draft) -> InlineKeyboardMarkup:
    token = draft.id
    if draft.has_time:
        first = [
            ("✅ Bestätigen", f"t:s:{token}"),
            ("✏️ Ändern", f"t:m:{token}"),
        ]
    else:
        first = [("✏️ Ändern", f"t:m:{token}")]
    return _buttons(
        first,
        [
            ("5 Min.", f"t:q:{token}:5"),
            ("15 Min.", f"t:q:{token}:15"),
            ("30 Min.", f"t:q:{token}:30"),
        ],
        [
            ("1 Std.", f"t:q:{token}:60"),
            ("2 Std.", f"t:q:{token}:120"),
            ("Andere Zeit", f"t:m:{token}"),
        ],
        [("🗑 Verwerfen", f"t:c:{token}")],
    )


def _edit_text(state: _Edit, tz) -> str:
    lines = [
        "✏️ Timer ändern",
        f"#{state.timer_id} · {format_stamp(state.old_due, tz)}",
        _short(state.text, 1000),
        "",
    ]
    if state.new_due is None:
        lines.append("Wähle eine neue Zeit.")
    else:
        lines.append(f"Neu: {format_stamp(state.new_due, tz)}")
    return "\n".join(lines)


def _edit_keyboard(state: _Edit) -> InlineKeyboardMarkup:
    token = state.token
    if state.new_due is not None:
        return _buttons(
            [("💾 Speichern", f"t:es:{token}")],
            [("Abbrechen", f"t:ec:{token}")],
        )
    return _buttons(
        [
            ("5 Min.", f"t:eq:{token}:5"),
            ("15 Min.", f"t:eq:{token}:15"),
            ("30 Min.", f"t:eq:{token}:30"),
        ],
        [
            ("1 Std.", f"t:eq:{token}:60"),
            ("2 Std.", f"t:eq:{token}:120"),
            ("Andere Zeit", f"t:em:{token}"),
        ],
        [("Abbrechen", f"t:ec:{token}")],
    )


def _delete_text(state: _Delete, tz) -> str:
    return (
        "🗑 Timer löschen?\n"
        f"#{state.timer_id} · {format_stamp(state.due_at, tz)}\n"
        f"{_short(state.text, 1000)}"
    )


def _delete_keyboard(state: _Delete) -> InlineKeyboardMarkup:
    return _buttons(
        [("🗑 Löschen", f"t:xd:{state.token}")],
        [("Abbrechen", f"t:xc:{state.token}")],
    )


def _short(text: str, limit: int = 160) -> str:
    clean = text.replace("\n", " ").strip()
    return clean if len(clean) <= limit else clean[:limit] + "…"


def _timer_line(timer: Timer, tz, now: datetime) -> str:
    suffix = " · überfällig" if timer.due_at <= now.astimezone(dt_timezone.utc) else ""
    return (
        f"#{timer.id} · {format_stamp(timer.due_at, tz)}{suffix} · "
        f"{_short(timer.text)}"
    )


def _list_text(timers: list[Timer], tz, now: datetime) -> str:
    if not timers:
        return "Keine offenen Timer."
    moment = now.astimezone(dt_timezone.utc)
    tomorrow_start = local_day_bounds(moment, tz, 1)[0]
    day_after_start = local_day_bounds(moment, tz, 2)[0]
    week_end = local_day_bounds(moment, tz, 7)[1]
    overdue = [timer for timer in timers if timer.due_at <= moment]
    today = [
        timer
        for timer in timers
        if moment < timer.due_at < tomorrow_start
    ]
    tomorrow = [
        timer
        for timer in timers
        if tomorrow_start <= timer.due_at < day_after_start
    ]
    week = [
        timer
        for timer in timers
        if day_after_start <= timer.due_at < week_end
    ]
    lines: list[str] = []
    for title, items in (
        ("Überfällig", overdue),
        ("Heute", today),
        ("Morgen", tomorrow),
        ("Nächste sieben Tage", week),
        ("Alle offenen Timer", timers),
    ):
        if not items:
            continue
        lines.append(f"{title}:")
        lines.extend(_timer_line(timer, tz, moment) for timer in items)
        lines.append("")
    result = "\n".join(lines).strip()
    if len(result) > 3500:
        result = result[:3490].rstrip() + "\n…"
    return result


def _list_keyboard(timers: list[Timer], user_id: int) -> InlineKeyboardMarkup | None:
    rows: list[list[tuple[str, str]]] = []
    for timer in timers:
        if timer.creator_id != user_id:
            continue
        rows.append(
            [
                (f"Ändern #{timer.id}", f"t:e:{timer.id}"),
                (f"Löschen #{timer.id}", f"t:x:{timer.id}"),
            ]
        )
        if len(rows) >= MAX_LIST_BUTTONS:
            break
    return _buttons(*rows) if rows else None


def _parse_manual(text: str):
    parts = (text or "").strip().split()
    if len(parts) != 2:
        raise TimerTimeError("Bitte im Format TT.MM.JJJJ HH:MM senden.")
    return parse_date(parts[0]), parse_time(parts[1])


async def _edit_query(query, text: str, markup: InlineKeyboardMarkup | None = None) -> None:
    try:
        await query.edit_message_text(text, reply_markup=markup)
    except Exception as exc:
        log.error("Nachricht konnte nicht ersetzt werden: %s", type(exc).__name__)


class TimerBot:
    def __init__(
        self,
        config: Config,
        store: TimerStore,
        core: TimerCore,
        directory: UserDirectory,
        stt: SttManager | None,
        dispatcher: "TimerDispatcher | None" = None,
        dialog: DialogManager | None = None,
    ):
        self.config = config
        self.store = store
        self.core = core
        self.directory = directory
        self.stt = stt
        self.dispatcher = dispatcher
        self.dialog = dialog
        self._manual: dict[tuple[int, int], _Manual] = {}
        self._edits: dict[str, _Edit] = {}
        self._deletes: dict[str, _Delete] = {}

    def _now(self) -> datetime:
        return datetime.now(dt_timezone.utc)

    def _prune(self, now: datetime) -> None:
        for key, pending in list(self._manual.items()):
            if pending.expires_at <= now:
                self._manual.pop(key, None)
        for token, state in list(self._edits.items()):
            if state.expires_at <= now:
                self._edits.pop(token, None)
        for token, state in list(self._deletes.items()):
            if state.expires_at <= now:
                self._deletes.pop(token, None)

    def _set_manual(
        self, *, kind: str, ref: str, chat_id: int, user_id: int, message_id: int
    ) -> None:
        now = self._now()
        self._manual[(chat_id, user_id)] = _Manual(
            kind=kind,
            ref=ref,
            chat_id=chat_id,
            user_id=user_id,
            prompt_message_id=message_id,
            expires_at=now + timedelta(seconds=DRAFT_SECONDS),
        )

    def _take_manual(
        self, *, chat_id: int, user_id: int, message_id: int, is_group: bool
    ) -> _Manual | None:
        now = self._now()
        self._prune(now)
        pending = self._manual.get((chat_id, user_id))
        if pending is None:
            return None
        if is_group and pending.prompt_message_id != message_id:
            return None
        self._manual.pop((chat_id, user_id), None)
        return pending

    def _take_edit(self, token: str, chat_id: int, user_id: int) -> _Edit:
        now = self._now()
        self._prune(now)
        state = self._edits.get(token)
        if state is None:
            raise TimerDraftError("Die Änderung ist abgelaufen.")
        if state.chat_id != chat_id or state.user_id != user_id:
            raise TimerDraftError("Diese Änderung gehört zu einer anderen Anfrage.")
        return state

    def _take_delete(self, token: str, chat_id: int, user_id: int) -> _Delete:
        now = self._now()
        self._prune(now)
        state = self._deletes.get(token)
        if state is None:
            raise TimerDraftError("Die Löschbestätigung ist abgelaufen.")
        if state.chat_id != chat_id or state.user_id != user_id:
            raise TimerDraftError("Diese Löschbestätigung gehört zu einer anderen Anfrage.")
        return state

    async def on_update(
        self, update: Update, context: ContextTypes.DEFAULT_TYPE
    ) -> None:
        message = update.effective_message
        chat = update.effective_chat
        user = update.effective_user
        if message is None or chat is None or user is None:
            return
        if not _is_allowed(update, self.config):
            return
        if not _is_addressed(update, context.bot.id, context.bot.username or ""):
            return
        text = message.text or ""
        if text.startswith("/"):
            await self._command(update, context)
            return
        if message.voice or message.audio:
            await self._audio(update, context)
            return
        if message.document:
            await message.reply_text("Dokumente werden nicht verarbeitet.")
            return
        if not text or not text.strip():
            return
        if await self._manual_reply(update, context, text):
            return
        if chat.type in ("group", "supergroup"):
            text = _strip_mention(text, context.bot.username or "")
        if not text:
            return
        await self._text(update, text)

    async def on_callback(
        self, update: Update, context: ContextTypes.DEFAULT_TYPE
    ) -> None:
        query = update.callback_query
        if query is None or query.message is None or query.from_user is None:
            return
        data = query.data or ""
        if not data.startswith("t:"):
            await query.answer()
            return
        if not _is_allowed(update, self.config):
            await query.answer()
            return
        try:
            await self._callback(query, data)
        except TimerPermissionError as exc:
            await query.answer(str(exc), show_alert=True)
        except (TimerDraftError, TimerCoreError, TimerTimeError) as exc:
            await query.answer(str(exc), show_alert=True)
        except Exception as exc:
            log.error("Timer-Button fehlgeschlagen: %s", type(exc).__name__)
            await query.answer(
                "Das konnte gerade nicht ausgeführt werden.", show_alert=True
            )

    async def _callback(self, query, data: str) -> None:
        chat_id = query.message.chat_id
        user_id = query.from_user.id
        parts = data.split(":")
        action = parts[1] if len(parts) > 1 else ""
        if action == "mc":
            self._manual.pop((chat_id, user_id), None)
            await query.answer("Abgebrochen.")
            await _edit_query(query, "Abgebrochen.")
            return
        if action == "q" and len(parts) == 4:
            draft_id, minutes_text = parts[2], parts[3]
            try:
                minutes = int(minutes_text)
            except ValueError:
                await query.answer("Ungültige Zeit.", show_alert=True)
                return
            draft = await asyncio.to_thread(
                self.core.select_relative,
                draft_id,
                chat_id=chat_id,
                creator_id=user_id,
                minutes=minutes,
                now=self._now(),
            )
            await query.answer(f"{minutes} Minuten gewählt.")
            await _edit_query(query, _draft_text(draft, self.config.timezone),
                              _draft_keyboard(draft))
            return
        if action == "s" and len(parts) == 3:
            timer = await asyncio.to_thread(
                self.core.confirm,
                parts[2],
                chat_id=chat_id,
                creator_id=user_id,
                now=self._now(),
            )
            await query.answer("Timer gespeichert.")
            await _edit_query(
                query,
                f"✅ Timer gespeichert\n#{timer.id} · "
                f"{format_stamp(timer.due_at, self.config.timezone)}\n{timer.text}",
                None,
            )
            return
        if action == "c" and len(parts) == 3:
            await asyncio.to_thread(
                self.core.cancel,
                parts[2],
                chat_id=chat_id,
                creator_id=user_id,
                now=self._now(),
            )
            await query.answer("Abgebrochen.")
            await _edit_query(query, "Abgebrochen.")
            return
        if action == "z" and len(parts) == 3:
            await query.answer("Wähle eine Zeit.")
            return
        if action == "m" and len(parts) == 3:
            draft = self._find_draft(chat_id, user_id, parts[2])
            if draft is None:
                await query.answer("Der Entwurf ist abgelaufen.", show_alert=True)
                return
            self._set_manual(
                kind="draft",
                ref=draft.id,
                chat_id=chat_id,
                user_id=user_id,
                message_id=query.message.message_id,
            )
            await query.answer()
            await _edit_query(
                query,
                f"{_draft_text(draft, self.config.timezone)}\n\n"
                "Sende die Zeit als TT.MM.JJJJ HH:MM.",
                _buttons([("Abbrechen", "t:mc")]),
            )
            return
        if action == "e" and len(parts) == 3:
            timer = await asyncio.to_thread(self.store.get_open, chat_id, int(parts[2]))
            if timer is None:
                await query.answer("Der Timer ist nicht mehr offen.", show_alert=True)
                return
            if timer.creator_id != user_id:
                await query.answer(
                    "Nur der Ersteller kann diesen Timer ändern.", show_alert=True
                )
                return
            token = secrets.token_urlsafe(9)
            state = _Edit(
                token=token,
                chat_id=chat_id,
                user_id=user_id,
                timer_id=timer.id,
                text=timer.text,
                old_due=timer.due_at,
                new_due=None,
                expires_at=self._now() + timedelta(seconds=EDIT_SECONDS),
            )
            self._edits[token] = state
            await query.answer()
            await _edit_query(
                query, _edit_text(state, self.config.timezone), _edit_keyboard(state)
            )
            return
        if action == "eq" and len(parts) == 4:
            state = self._take_edit(parts[2], chat_id, user_id)
            try:
                minutes = int(parts[3])
            except ValueError:
                await query.answer("Ungültige Zeit.", show_alert=True)
                return
            state = replace(
                state,
                new_due=relative_due(minutes, self._now()),
                expires_at=self._now() + timedelta(seconds=EDIT_SECONDS),
            )
            self._edits[state.token] = state
            await query.answer(f"{minutes} Minuten gewählt.")
            await _edit_query(
                query, _edit_text(state, self.config.timezone), _edit_keyboard(state)
            )
            return
        if action == "em" and len(parts) == 3:
            state = self._take_edit(parts[2], chat_id, user_id)
            self._set_manual(
                kind="edit",
                ref=state.token,
                chat_id=chat_id,
                user_id=user_id,
                message_id=query.message.message_id,
            )
            await query.answer()
            await _edit_query(
                query,
                f"{_edit_text(state, self.config.timezone)}\n\n"
                "Sende die Zeit als TT.MM.JJJJ HH:MM.",
                _buttons([("Abbrechen", "t:mc")]),
            )
            return
        if action == "es" and len(parts) == 3:
            state = self._take_edit(parts[2], chat_id, user_id)
            if state.new_due is None:
                await query.answer("Es ist noch keine Zeit gewählt.", show_alert=True)
                return
            updated = await asyncio.to_thread(
                self.store.update_if_unchanged,
                chat_id,
                state.timer_id,
                state.text,
                state.old_due,
                state.text,
                state.new_due,
            )
            if updated is None:
                self._edits.pop(state.token, None)
                await query.answer(
                    "Der Timer wurde inzwischen geändert oder gelöscht.",
                    show_alert=True,
                )
                return
            self._edits.pop(state.token, None)
            await query.answer("Timer geändert.")
            await _edit_query(
                query,
                f"✅ Timer geändert\n#{updated.id} · "
                f"{format_stamp(updated.due_at, self.config.timezone)}\n{updated.text}",
                None,
            )
            return
        if action == "ec" and len(parts) == 3:
            self._edits.pop(parts[2], None)
            await query.answer("Abgebrochen.")
            await _edit_query(query, "Abgebrochen.")
            return
        if action == "x" and len(parts) == 3:
            timer = await asyncio.to_thread(self.store.get_open, chat_id, int(parts[2]))
            if timer is None:
                await query.answer("Der Timer ist nicht mehr offen.", show_alert=True)
                return
            if timer.creator_id != user_id:
                await query.answer(
                    "Nur der Ersteller kann diesen Timer löschen.", show_alert=True
                )
                return
            token = secrets.token_urlsafe(9)
            state = _Delete(
                token=token,
                chat_id=chat_id,
                user_id=user_id,
                timer_id=timer.id,
                text=timer.text,
                due_at=timer.due_at,
                expires_at=self._now() + timedelta(seconds=DELETE_SECONDS),
            )
            self._deletes[token] = state
            await query.answer()
            await _edit_query(
                query, _delete_text(state, self.config.timezone),
                _delete_keyboard(state),
            )
            return
        if action == "xd" and len(parts) == 3:
            state = self._take_delete(parts[2], chat_id, user_id)
            deleted = await asyncio.to_thread(
                self.store.delete_if_unchanged,
                chat_id,
                state.timer_id,
                state.text,
                state.due_at,
            )
            self._deletes.pop(state.token, None)
            if deleted is None:
                await query.answer(
                    "Der Timer wurde inzwischen geändert oder gelöscht.",
                    show_alert=True,
                )
                return
            await query.answer("Timer gelöscht.")
            await _edit_query(query, f"🗑 Gelöscht: {deleted.text}", None)
            return
        if action == "xc" and len(parts) == 3:
            self._deletes.pop(parts[2], None)
            await query.answer("Abgebrochen.")
            await _edit_query(query, "Abgebrochen.")
            return
        await query.answer()

    def _find_draft(self, chat_id: int, user_id: int, draft_id: str) -> Draft | None:
        for draft in self.core.list_drafts(
            chat_id=chat_id, creator_id=user_id, now=self._now()
        ):
            if draft.id == draft_id:
                return draft
        return None

    async def _manual_reply(
        self, update: Update, context: ContextTypes.DEFAULT_TYPE, text: str
    ) -> bool:
        message = update.effective_message
        chat = update.effective_chat
        user = update.effective_user
        if message is None or chat is None or user is None:
            return False
        is_group = chat.type in ("group", "supergroup")
        reply = message.reply_to_message
        reply_id = 0
        if is_group:
            if reply is None or reply.from_user is None:
                return False
            if reply.from_user.id != context.bot.id:
                return False
            reply_id = reply.message_id
        pending = self._manual.get((chat.id, user.id))
        if pending is None:
            return False
        if is_group and reply_id != pending.prompt_message_id:
            return False
        self._prune(self._now())
        pending = self._manual.get((chat.id, user.id))
        if pending is None:
            return False
        try:
            day, clock = _parse_manual(text)
            if pending.kind == "draft":
                draft = await asyncio.to_thread(
                    self.core.select_text,
                    pending.ref,
                    chat_id=chat.id,
                    creator_id=user.id,
                    date_text=day.isoformat(),
                    time_text=clock.isoformat(),
                    now=self._now(),
                )
                self._manual.pop((chat.id, user.id), None)
                await message.reply_text(
                    _draft_text(draft, self.config.timezone),
                    reply_markup=_draft_keyboard(draft),
                )
            else:
                state = self._edits.get(pending.ref)
                if state is None or state.expires_at <= self._now():
                    self._manual.pop((chat.id, user.id), None)
                    self._edits.pop(pending.ref, None)
                    raise TimerDraftError("Die Änderung ist abgelaufen.")
                from modules.timer_time import absolute_due

                due = absolute_due(day, clock, self.config.timezone, self._now())
                state = replace(
                    state,
                    new_due=due,
                    expires_at=self._now() + timedelta(seconds=EDIT_SECONDS),
                )
                self._edits[state.token] = state
                self._manual.pop((chat.id, user.id), None)
                await message.reply_text(
                    _edit_text(state, self.config.timezone),
                    reply_markup=_edit_keyboard(state),
                )
        except (TimerTimeError, TimerCoreError) as exc:
            await message.reply_text(str(exc))
        return True

    def _dialog_response(
        self,
        chat_id: int,
        user_id: int,
        text: str,
        when: datetime,
        is_group: bool,
    ) -> DialogReply:
        if self.dialog is None:
            return DialogReply(text="Der Dialog ist nicht konfiguriert.")
        return self.dialog.respond(
            chat_id=chat_id,
            user_id=user_id,
            text=text,
            when=when,
            is_group=is_group,
        )

    async def _placeholder(self, message, task):
        done, _ = await asyncio.wait({task}, timeout=1.0)
        if task in done:
            return None
        try:
            return await message.reply_text("Einen Moment…")
        except Exception as exc:
            log.error("Platzhalter fehlgeschlagen: %s", type(exc).__name__)
            return None

    async def _deliver(
        self,
        message,
        reply: DialogReply,
        status,
        chat,
        user,
        when: datetime,
    ) -> None:
        text = reply.text
        markup = None
        if reply.draft is not None:
            try:
                self.core.clear_drafts(
                    chat_id=chat.id, creator_id=user.id, now=when
                )
                base = await asyncio.to_thread(
                    self.core.propose,
                    chat_id=chat.id,
                    creator_id=user.id,
                    text=reply.draft.content,
                    now=when,
                    is_group=chat.type in ("group", "supergroup"),
                )
                draft = await asyncio.to_thread(
                    self.core.select_due,
                    base.id,
                    chat_id=chat.id,
                    creator_id=user.id,
                    due_at=reply.draft.due_at,
                    now=when,
                )
                preview = _draft_text(draft, self.config.timezone)
                text = f"{text.strip()}\n\n{preview}" if text and text.strip() else preview
                markup = _draft_keyboard(draft)
            except TimerPermissionError:
                return
            except (TimerCoreError, TimerTimeError) as exc:
                text = str(exc)
            except Exception as exc:
                log.error("Vorschau fehlgeschlagen: %s", type(exc).__name__)
                text = "Ich konnte keinen Entwurf erstellen. Bitte versuch es erneut."
        if not text:
            text = "Wie kann ich dir helfen?"
        if status is not None:
            try:
                await status.edit_text(text, reply_markup=markup)
                return
            except Exception as exc:
                log.error("Platzhalter konnte nicht ersetzt werden: %s", type(exc).__name__)
        try:
            await message.reply_text(text, reply_markup=markup)
        except Exception as exc:
            log.error("Antwort konnte nicht gesendet werden: %s", type(exc).__name__)

    async def _text(self, update: Update, text: str) -> None:
        message = update.effective_message
        chat = update.effective_chat
        user = update.effective_user
        if message is None or chat is None or user is None:
            return
        when = _message_time(update, self.config)
        await message.chat.send_action("typing")
        task = asyncio.create_task(
            asyncio.to_thread(
                self._dialog_response,
                chat.id,
                user.id,
                text,
                when,
                chat.type in ("group", "supergroup"),
            )
        )
        status = await self._placeholder(message, task)
        try:
            reply = await asyncio.wait_for(task, timeout=90)
        except asyncio.TimeoutError:
            reply = DialogReply(
                text="Das dauert gerade zu lange. Bitte versuch es noch einmal."
            )
        except Exception as exc:
            log.error("Dialog fehlgeschlagen: %s", type(exc).__name__)
            reply = DialogReply(
                text="Ich konnte gerade nicht antworten. Bitte versuch es erneut."
            )
        await self._deliver(message, reply, status, chat, user, when)

    async def _audio(
        self, update: Update, context: ContextTypes.DEFAULT_TYPE
    ) -> None:
        message = update.effective_message
        chat = update.effective_chat
        user = update.effective_user
        media = message.voice or message.audio if message is not None else None
        if message is None or chat is None or user is None or media is None:
            return
        if self.stt is None:
            await message.reply_text("Sprachnachrichten sind nicht aktiviert.")
            return
        duration = int(getattr(media, "duration", 0) or 0)
        if duration > self.config.parakeet_max_seconds:
            await message.reply_text(
                f"Die Sprachnachricht ist zu lang (maximal "
                f"{self.config.parakeet_max_seconds} Sekunden)."
            )
            return
        size = int(getattr(media, "file_size", 0) or 0)
        if size > self.config.parakeet_max_bytes:
            await message.reply_text("Die Audiodatei ist zu groß.")
            return
        try:
            telegram_file = await media.get_file()
            data = bytes(await telegram_file.download_as_bytearray())
        except Exception as exc:
            log.error("Audio-Download fehlgeschlagen: %s", type(exc).__name__)
            await message.reply_text("Die Audiodatei konnte nicht geladen werden.")
            return
        if len(data) > self.config.parakeet_max_bytes:
            await message.reply_text("Die Audiodatei ist zu groß.")
            return
        suffix = ".ogg"
        file_path = getattr(telegram_file, "file_path", "") or ""
        if "." in file_path.rsplit("/", 1)[-1]:
            suffix = "." + file_path.rsplit(".", 1)[-1].lower()
        when = _message_time(update, self.config)
        await message.chat.send_action("typing")

        async def work() -> DialogReply:
            transcript = await asyncio.to_thread(
                self.stt.transcribe_audio, data, suffix
            )
            if not transcript or not transcript.strip():
                return DialogReply(
                    text="Ich habe nichts verstanden. Bitte sprich noch einmal deutlich."
                )
            return await asyncio.to_thread(
                self._dialog_response,
                chat.id,
                user.id,
                transcript,
                when,
                chat.type in ("group", "supergroup"),
            )

        task = asyncio.create_task(work())
        status = await self._placeholder(message, task)
        try:
            reply = await asyncio.wait_for(task, timeout=90)
        except asyncio.TimeoutError:
            reply = DialogReply(
                text="Das dauert gerade zu lange. Bitte versuch es noch einmal."
            )
        except SttError as exc:
            log.error("STT fehlgeschlagen: %s", type(exc).__name__)
            reply = DialogReply(text=str(exc))
        except Exception as exc:
            log.error("Sprachverarbeitung fehlgeschlagen: %s", type(exc).__name__)
            reply = DialogReply(
                text="Die Sprachnachricht konnte nicht verarbeitet werden."
            )
        await self._deliver(message, reply, status, chat, user, when)

    async def _command(
        self, update: Update, context: ContextTypes.DEFAULT_TYPE
    ) -> None:
        message = update.effective_message
        chat = update.effective_chat
        user = update.effective_user
        if message is None or chat is None or user is None:
            return
        command = _command_for_me(message.text or "", context.bot.username or "")
        if command not in COMMANDS:
            return
        if command == "/start":
            await message.reply_text(
                "Hallo! Ich bin dein Erinnerungsassistent. Erzähl mir einfach, "
                "woran ich dich wann erinnern soll. Du kannst auch erst einmal "
                "normal mit mir sprechen."
            )
        elif command == "/help":
            await message.reply_text(
                "Sag mir natürlich, woran und wann ich dich erinnern soll. "
                "Ich zeige dir den Entwurf mit Datum und Uhrzeit; bestätigen, "
                "ändern oder verwerfen kannst du ihn über die Buttons. "
                "Befehle: /liste, /status, /reset"
            )
        elif command == "/liste":
            timers = await asyncio.to_thread(self.store.open_for_chat, chat.id, LIST_LIMIT)
            markup = _list_keyboard(timers, user.id)
            await message.reply_text(
                _list_text(timers, self.config.timezone, self._now()),
                reply_markup=markup,
            )
        elif command == "/status":
            count = await asyncio.to_thread(self.store.count_open, chat.id)
            running = (
                self.dispatcher is not None and self.dispatcher.running
            )
            await message.reply_text(
                f"Timer · {count} offene · Scheduler "
                f"{'läuft' if running else 'nicht aktiv'}"
            )
        elif command == "/reset":
            count = await asyncio.to_thread(
                self.core.clear_drafts,
                chat_id=chat.id,
                creator_id=user.id,
                now=self._now(),
            )
            self._manual.pop((chat.id, user.id), None)
            if self.dialog is not None:
                await asyncio.to_thread(
                    self.dialog.reset, chat.id, user.id, self._now()
                )
            await message.reply_text(
                f"{count} offene Entwürfe verworfen. Gespeicherte Timer bleiben erhalten."
            )


class TimerDispatcher:
    def __init__(
        self,
        store: TimerStore,
        config: Config,
        interval: int = POLL_SECONDS,
    ):
        self.store = store
        self.config = config
        self.interval = interval
        self._retry: dict[int, tuple[int, float]] = {}
        self._task: asyncio.Task | None = None

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    def can_send(self, timer: Timer) -> bool:
        if timer.creator_id not in self.config.allowed_user_ids:
            return False
        if timer.chat_id > 0:
            return timer.chat_id == timer.creator_id
        return timer.chat_id in self.config.allowed_group_ids

    async def run(self, bot) -> None:
        while True:
            try:
                await self.dispatch_due(bot)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.error("Timerzustellung fehlgeschlagen: %s", type(exc).__name__)
            await asyncio.sleep(self.interval)

    async def dispatch_due(
        self, bot, now: datetime | None = None
    ) -> int:
        moment = now or self._now()
        rows = await asyncio.to_thread(self.store.due, moment)
        sent = 0
        loop = asyncio.get_running_loop()
        for row in rows:
            current = await asyncio.to_thread(self.store.get_open, row.chat_id, row.id)
            if current is None or current.due_at > moment:
                continue
            if not self.can_send(current):
                continue
            retry = self._retry.get(current.id)
            if retry is not None and loop.time() < retry[1]:
                continue
            try:
                payload = f"🔔 Erinnerung\n\n{current.text}"
                for chunk in _split_text(payload, 4000):
                    await bot.send_message(chat_id=current.chat_id, text=chunk)
            except Exception as exc:
                attempts = (retry[0] if retry else 0) + 1
                delay = min(
                    MAX_RETRY_SECONDS,
                    self.interval * (2 ** min(attempts, MAX_SEND_ATTEMPTS)),
                )
                self._retry[current.id] = (attempts, loop.time() + delay)
                log.error("Timer nicht gesendet: %s", type(exc).__name__)
                continue
            self._retry.pop(current.id, None)
            marked = await asyncio.to_thread(
                self.store.mark_sent,
                current.chat_id,
                current.id,
                current.due_at,
                current.text,
                self._now(),
            )
            if not marked:
                log.error("Timer konnte nicht als gesendet markiert werden")
            else:
                sent += 1
        return sent

    async def start(self, bot) -> None:
        if not self.running:
            self._task = asyncio.create_task(self.run(bot))

    async def stop(self) -> None:
        task, self._task = self._task, None
        if task is None:
            return
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

    @staticmethod
    def _now() -> datetime:
        return datetime.now(dt_timezone.utc)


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


def run_gemma_duckling_bot(config: Config, engine: GemmaEngine) -> None:
    store = TimerStore(config.state_dir / "timers.sqlite3")
    duckling = DucklingClient(
        config.duckling_host,
        config.duckling_port,
        config.duckling_timeout,
    )
    dialog = DialogManager(
        engine,
        duckling,
        config.timezone,
        config.context_tokens,
        config.output_tokens,
    )
    core = TimerCore.from_config(config, store, intent=None)
    dispatcher = TimerDispatcher(store, config)
    directory = UserDirectory(config.user_labels)
    stt = _make_stt(config)
    if stt is not None and config.parakeet_preload:
        try:
            stt.ensure_started()
            log.info("Parakeet vorgeladen")
        except Exception as exc:
            log.error("Parakeet-Preload fehlgeschlagen: %s", type(exc).__name__)
    bot = TimerBot(
        config, store, core, directory, stt, dispatcher, dialog
    )

    async def handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
        await bot.on_update(update, context)

    async def callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
        await bot.on_callback(update, context)

    async def post_init(application: Application):
        await dispatcher.start(application.bot)

    async def post_shutdown(application: Application):
        await dispatcher.stop()

    application = (
        Application.builder()
        .token(config.telegram_token)
        .post_init(post_init)
        .post_shutdown(post_shutdown)
        .build()
    )
    application.add_handler(MessageHandler(filters.ALL, handler))
    application.add_handler(CallbackQueryHandler(callback))
    log.info("Gemma-Duckling-Dienst gestartet")
    try:
        application.run_polling(drop_pending_updates=True)
    finally:
        dialog.close()
        if stt is not None:
            stt.close()
