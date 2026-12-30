"""Deterministic test notice and compact time diagnostics."""
from __future__ import annotations

from dataclasses import dataclass

from modules.duckling import TimeAnalysis
from modules.time_resolver import bodies

TEST_NOTICE = "🧪 Testbetrieb · keine Speicherung oder Zustellung"
SEPARATOR = "─────────────"


@dataclass(frozen=True)
class DebugInfo:
    time: TimeAnalysis | None
    gemma_seconds: float | None
    stt_seconds: float | None = None
    transcript: str | None = None


def with_test_notice(text: str) -> str:
    clean = (text or "").rstrip()
    if not clean:
        return TEST_NOTICE
    return f"{clean}\n\n{TEST_NOTICE}"


def _seconds(value: float | None) -> str:
    if value is None:
        return "-"
    return f"{value:.2f}".replace(".", ",") + " s"


def _milliseconds(seconds: float | None) -> str:
    if seconds is None:
        return "-"
    return f"{seconds * 1000:.0f} ms"


def debug_text(info: DebugInfo) -> str:
    lines = ["🧪 Analyse"]
    if info.time is None:
        lines.extend(["Zeit: Fehler", "Duckling: -", "Ziel: -"])
    else:
        result = info.time.result
        spans = ", ".join(bodies(result)) or "-"
        lines.append(f"Zeit: {result.status}")
        if info.time.error:
            lines.append(f"Duckling: Fehler ({info.time.error})")
        else:
            lines.append(f"Duckling: {spans}")
        target = (
            result.local.strftime("%d.%m.%Y %H:%M")
            if result.local is not None
            else "-"
        )
        lines.append(f"Ziel: {target}")
    lines.extend([
        f"Gemma: {_seconds(info.gemma_seconds)}",
        f"Duckling: {_milliseconds(info.time.seconds if info.time else None)}",
    ])
    if info.stt_seconds is not None or info.transcript is not None:
        lines.append(f"STT: {_seconds(info.stt_seconds)}")
        lines.append(f"Transkript: {info.transcript or '-'}")
    return f"{SEPARATOR}\n" + "\n".join(lines)
