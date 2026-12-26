"""Deterministic plain-text formatting for Telegram output and state."""
from __future__ import annotations

import re


def plain_telegram_text(text: str) -> str:
    clean = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    clean = re.sub(r"^```[^\n]*\n?", "", clean, flags=re.MULTILINE)
    clean = re.sub(
        r"^[ \t]{0,3}#{1,6}[ \t]+", "", clean, flags=re.MULTILINE
    )
    clean = clean.replace("**", "").replace("__", "")
    clean = re.sub(r"(?<![\w*])\*([^*\n]+)\*(?![\w*])", r"\1", clean)
    clean = re.sub(r"(?<!\w)_([^_\n]+)_(?!\w)", r"\1", clean)
    clean = re.sub(r"`([^`\n]+)`", r"\1", clean)
    clean = re.sub(
        r"^[ \t]*[*+-][ \t]+", "• ", clean, flags=re.MULTILINE
    )
    clean = re.sub(
        r"^•[ \t]+(\d{1,2}\.\d{1,2}\.\d{4}):?[ \t]*$",
        r"\1",
        clean,
        flags=re.MULTILINE,
    )
    clean = re.sub(
        r"\s*\(\s*Termin\s+T[1-9]\d*\s*\)",
        "",
        clean,
        flags=re.IGNORECASE,
    )
    clean = re.sub(
        r"\s*\(\s*T[1-9]\d*\s*\)", "", clean, flags=re.IGNORECASE
    )
    clean = re.sub(
        r"\bTermin\s+T[1-9]\d*\b", "", clean, flags=re.IGNORECASE
    )
    clean = re.sub(r"\bT[1-9]\d*\b", "", clean)
    clean = re.sub(r"[ \t]{2,}", " ", clean)
    clean = re.sub(r"[ \t]+([.,;:!?])", r"\1", clean)
    clean = re.sub(r"[ \t]+\n", "\n", clean)
    clean = re.sub(r"\n{3,}", "\n\n", clean)
    return clean.strip() or (text or "").strip()
