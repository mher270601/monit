import hashlib
import logging
import time
from urllib.parse import urlparse

import feedparser

from ..db import connect, now

log = logging.getLogger(__name__)


def domain_of(url: str) -> str:
    host = urlparse(url).netloc.lower()
    return host[4:] if host.startswith("www.") else host


def store_item(con, source: str, url: str, title: str, text: str, published: float, domain: str | None = None) -> bool:
    h = hashlib.sha256(url.encode()).hexdigest()
    cur = con.execute(
        "INSERT OR IGNORE INTO items(url_hash,source,domain,url,title,text,published,fetched) VALUES(?,?,?,?,?,?,?,?)",
        (h, source, domain or domain_of(url), url, title.strip(), text.strip(), published, now()),
    )
    return cur.rowcount > 0


def fetch_rss(feeds: list[dict], max_age_hours: int = 48) -> int:
    added = 0
    cutoff = now() - max_age_hours * 3600
    with connect() as con:
        for f in feeds:
            try:
                parsed = feedparser.parse(f["url"], agent="monit/0.1")
            except Exception as e:
                log.warning("rss %s failed: %s", f["name"], e)
                continue
            for e in parsed.entries:
                url = e.get("link")
                if not url:
                    continue
                ts = time.mktime(e.published_parsed) if e.get("published_parsed") else now()
                if ts < cutoff:
                    continue
                text = e.get("summary", "")
                added += store_item(con, f["name"], url, e.get("title", ""), text, ts)
    return added
