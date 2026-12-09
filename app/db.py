import sqlite3
import time
from contextlib import contextmanager

from .config import DATA_DIR

SCHEMA = """
CREATE TABLE IF NOT EXISTS items (
  id INTEGER PRIMARY KEY, url_hash TEXT UNIQUE, source TEXT, domain TEXT,
  url TEXT, title TEXT, text TEXT, published REAL, fetched REAL,
  status TEXT DEFAULT 'new', story_id INTEGER
);
CREATE TABLE IF NOT EXISTS stories (
  id INTEGER PRIMARY KEY, category INTEGER, title TEXT, created REAL,
  status TEXT DEFAULT 'collecting',   -- collecting|pending|approved|rejected|published|failed|expired
  confidence REAL, headline TEXT, hook TEXT, unconfirmed INTEGER DEFAULT 0,
  image_path TEXT, sources TEXT, approval_msg_id INTEGER, note TEXT
);
CREATE TABLE IF NOT EXISTS posts (
  story_id INTEGER, platform TEXT, status TEXT, result TEXT, ts REAL,
  PRIMARY KEY (story_id, platform)
);
CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT);
"""


@contextmanager
def connect():
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DATA_DIR / "monit.db", timeout=30)
    con.row_factory = sqlite3.Row
    try:
        yield con
        con.commit()
    finally:
        con.close()


def init_db():
    with connect() as con:
        con.executescript(SCHEMA)


def now() -> float:
    return time.time()
