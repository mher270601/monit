import logging
from urllib.parse import quote_plus

import feedparser

from .ingest.rss import domain_of

log = logging.getLogger(__name__)


def corroborate(title: str, limit: int = 15) -> list[dict]:
    """Search Google News RSS for independent coverage of the same story."""
    url = f"https://news.google.com/rss/search?q={quote_plus(title)}&hl=en-US&gl=US&ceid=US:en"
    try:
        parsed = feedparser.parse(url, agent="monit/0.1")
    except Exception as e:
        log.warning("corroboration failed: %s", e)
        return []
    out = []
    for e in parsed.entries[:limit]:
        src = e.get("source") or {}
        href = src.get("href", "")
        if not href:
            continue
        out.append({"title": e.get("title", ""), "domain": domain_of(href), "url": e.get("link", "")})
    return out
