"""Human-readable per-user and per-group summary files with atomic backup."""
from __future__ import annotations

import logging
import os
import re
import shutil
import tempfile
from datetime import date, datetime, time
from pathlib import Path

from modules.summary import Appointment, SummaryState

log = logging.getLogger("g4c_ctx.storage")

_TERM = re.compile(
    r"^- (?P<ref>T[1-9]\d*) \| (?P<date>\d{4}-\d{2}-\d{2}) \| "
    r"(?P<time>[0-2]\d:[0-5]\d|offen) \| (?P<title>.*?) \| (?P<owner>.*)$"
)


class StateError(RuntimeError):
    pass


def _escape(value: str) -> str:
    return (value or "").replace("\\", "\\\\").replace("|", "\\|")


def _unescape(value: str) -> str:
    return re.sub(r"\\([\\|])", r"\1", value)


def _scope_name(kind: str) -> str:
    if kind not in ("user", "group"):
        raise ValueError("Unbekannter Summary-Scope.")
    return kind


class StateStore:
    def __init__(self, root: Path | str):
        self.root = Path(root).expanduser() / "summaries"

    def _paths(self, kind: str, scope_id: int) -> tuple[Path, Path]:
        kind = _scope_name(kind)
        ident = int(scope_id)
        prefix = "summary_user" if kind == "user" else "summary_group"
        main = self.root / f"{prefix}_{ident}.md"
        return main, main.with_name(main.name + ".bak")

    def _ensure_root(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        os.chmod(self.root, 0o700)

    def load(self, kind: str, scope_id: int) -> SummaryState:
        main, backup = self._paths(kind, scope_id)
        if not main.exists():
            return SummaryState()
        try:
            return _parse(main.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, StateError):
            if backup.exists():
                try:
                    state = _parse(backup.read_text(encoding="utf-8"))
                    log.warning("Summary-Hauptdatei unlesbar; Backup geladen.")
                    return state
                except (OSError, UnicodeError, StateError):
                    pass
            raise StateError("Der gespeicherte Stand ist nicht lesbar.")

    def save(
        self,
        kind: str,
        scope_id: int,
        state: SummaryState,
        *,
        title: str,
        when: datetime,
    ) -> None:
        self._ensure_root()
        main, backup = self._paths(kind, scope_id)
        content = _render(state, title=title, scope_id=scope_id, when=when)
        fd, temp_name = tempfile.mkstemp(
            prefix=".summary-", suffix=".tmp", dir=self.root, text=True
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(content)
                handle.flush()
                os.fsync(handle.fileno())
            os.chmod(temp_name, 0o600)
            if main.exists():
                shutil.copyfile(main, backup)
                os.chmod(backup, 0o600)
            os.replace(temp_name, main)
            _fsync_dir(self.root)
        except BaseException:
            try:
                os.unlink(temp_name)
            except OSError:
                pass
            raise

    def delete(self, kind: str, scope_id: int) -> None:
        main, backup = self._paths(kind, scope_id)
        for path in (main, backup):
            try:
                path.unlink()
            except FileNotFoundError:
                pass
            except OSError as exc:
                raise StateError("Der gespeicherte Stand konnte nicht gelöscht werden.") from exc
        _fsync_dir(self.root)


def _fsync_dir(path: Path) -> None:
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    except OSError:
        return
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _render(
    state: SummaryState, *, title: str, scope_id: int, when: datetime
) -> str:
    lines = [
        f"# {title} ({scope_id})",
        "<!-- g4c-version: 1 -->",
        f"Stand: {when.strftime('%Y-%m-%d %H:%M')}",
        "",
        "## Notiz",
        state.note or "",
        "",
        "## Offen",
    ]
    lines.extend(f"- {_escape(item)}" for item in state.open_points)
    lines.extend(["", "## Termine"])
    for item in state.ordered():
        clock = item.time.strftime("%H:%M") if item.time else "offen"
        lines.append(
            f"- {item.ref} | {item.date.isoformat()} | {clock} | "
            f"{_escape(item.title)} | {_escape(item.owner or 'Unbekannt')}"
        )
    return "\n".join(lines) + "\n"


def _parse(text: str) -> SummaryState:
    if "<!-- g4c-version: 1 -->" not in text:
        raise StateError("Unbekanntes Summary-Format.")
    sections: dict[str, list[str]] = {}
    current: str | None = None
    for line in text.splitlines():
        if line.startswith("## "):
            current = line[3:].strip()
            sections[current] = []
            continue
        if current is not None:
            sections[current].append(line)
    if "Termine" not in sections:
        raise StateError("Terminabschnitt fehlt.")
    note_lines = [line for line in sections.get("Notiz", []) if line.strip()]
    note = "\n".join(note_lines).strip()
    open_points = tuple(
        _unescape(line[2:].strip())
        for line in sections.get("Offen", [])
        if line.startswith("- ") and line[2:].strip()
    )
    appointments: list[Appointment] = []
    seen: set[str] = set()
    for line in sections["Termine"]:
        if not line.startswith("- "):
            continue
        match = _TERM.match(line)
        if match is None:
            raise StateError("Terminzeile ist ungültig.")
        ref = match.group("ref")
        if ref in seen:
            raise StateError("Terminreferenz ist doppelt.")
        seen.add(ref)
        try:
            day = date.fromisoformat(match.group("date"))
            clock = (
                None
                if match.group("time") == "offen"
                else time.fromisoformat(match.group("time"))
            )
        except ValueError as exc:
            raise StateError("Terminzeile enthält ein ungültiges Datum.") from exc
        title = _unescape(match.group("title").strip())
        owner = _unescape(match.group("owner").strip()) or "Unbekannt"
        if not title:
            raise StateError("Terminzeile enthält keinen Titel.")
        appointments.append(
            Appointment(ref=ref, title=title, date=day, time=clock, source=0, owner=owner)
        )
    next_ref = max((int(item.ref[1:]) for item in appointments), default=0) + 1
    return SummaryState(
        note=note,
        open_points=open_points,
        appointments=tuple(sorted(appointments, key=lambda item: item.sort_key())),
        next_ref=next_ref,
        version=0,
    )
