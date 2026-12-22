"""Daily 00:05 in-memory consolidation without Telegram messages."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta


def next_summary_at(now: datetime) -> datetime:
    if now.tzinfo is None:
        raise ValueError("Scheduler benötigt eine Zeitzone.")
    target = now.replace(hour=0, minute=5, second=0, microsecond=0)
    if target <= now:
        target += timedelta(days=1)
    return target


async def daily_summary_loop(manager, timezone) -> None:
    while True:
        now = datetime.now(timezone)
        target = next_summary_at(now)
        await asyncio.sleep(max(0.0, (target - now).total_seconds()))
        await asyncio.to_thread(manager.consolidate_pending, datetime.now(timezone))
