"""Reads public Telegram channels with a user session (Telethon).

First run `python -m app.main tg-login` once to create the session file.
"""
import asyncio
import logging
from datetime import datetime, timedelta, timezone

from ..config import DATA_DIR, env
from ..db import connect
from .rss import store_item

log = logging.getLogger(__name__)
SESSION = str(DATA_DIR / "tg_reader")


def _client():
    from telethon import TelegramClient

    return TelegramClient(SESSION, int(env("TELEGRAM_API_ID")), env("TELEGRAM_API_HASH"))


def login():
    _client().start()


async def _fetch(channels: list[str], max_age_hours: int) -> int:
    added = 0
    cutoff = datetime.now(timezone.utc) - timedelta(hours=max_age_hours)
    async with _client() as client:
        with connect() as con:
            for ch in channels:
                try:
                    async for m in client.iter_messages(ch, limit=30):
                        if m.date < cutoff:
                            break
                        text = m.message or ""
                        if len(text) < 40:
                            continue
                        url = f"https://t.me/{ch}/{m.id}"
                        added += store_item(con, f"t.me/{ch}", url, text.split("\n")[0][:200], text,
                                            m.date.timestamp(), domain=f"t.me/{ch}")
                except Exception as e:
                    log.warning("telegram %s failed: %s", ch, e)
    return added


def fetch_telegram(channels: list[str], max_age_hours: int = 48) -> int:
    if not channels or not env("TELEGRAM_API_ID"):
        return 0
    return asyncio.run(_fetch(channels, max_age_hours))
