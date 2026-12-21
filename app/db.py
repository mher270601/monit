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
  status TEXT DEFAULT 'collecting',   -- collecting|pending|approved|scheduled|rejected|published|failed|expired
  confidence REAL, headline TEXT, hook TEXT, unconfirmed INTEGER DEFAULT 0,
  image_path TEXT, sources TEXT, approval_msg_id INTEGER, note TEXT, edited_text TEXT
);
CREATE TABLE IF NOT EXISTS posts (
  story_id INTEGER, platform TEXT, status TEXT, result TEXT, ts REAL,
  PRIMARY KEY (story_id, platform)
);
CREATE TABLE IF NOT EXISTS approval_messages (
  story_id INTEGER, chat_id TEXT, message_id INTEGER,
  PRIMARY KEY (story_id, chat_id)
);
CREATE TABLE IF NOT EXISTS scheduled_posts (
  story_id INTEGER PRIMARY KEY, scheduled_at INTEGER NOT NULL, timezone TEXT NOT NULL,
  platforms TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'scheduled',
  created_by TEXT NOT NULL, created_at INTEGER NOT NULL, error TEXT
);
CREATE INDEX IF NOT EXISTS scheduled_posts_due_idx ON scheduled_posts(status, scheduled_at);
CREATE TABLE IF NOT EXISTS schedule_requests (
  user_id TEXT PRIMARY KEY, story_id INTEGER NOT NULL, chat_id TEXT NOT NULL, created_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS edit_requests (
  user_id TEXT PRIMARY KEY, story_id INTEGER NOT NULL, chat_id TEXT NOT NULL, created_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS image_edit_requests (
  user_id TEXT PRIMARY KEY, story_id INTEGER NOT NULL, chat_id TEXT NOT NULL, created_at INTEGER NOT NULL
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
        story_columns = {row["name"] for row in con.execute("PRAGMA table_info(stories)")}
        if "edited_text" not in story_columns:
            con.execute("ALTER TABLE stories ADD COLUMN edited_text TEXT")


def now() -> float:
    return time.time()
