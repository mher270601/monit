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
  image_path TEXT, sources TEXT, approval_msg_id INTEGER, note TEXT, edited_text TEXT, image_paths TEXT,
  visual_asset_id INTEGER, visual_type TEXT, visual_credit TEXT, visual_source_url TEXT,
  visual_license TEXT, visual_license_url TEXT
);
CREATE TABLE IF NOT EXISTS posts (
  story_id INTEGER, platform TEXT, status TEXT, result TEXT, ts REAL,
  PRIMARY KEY (story_id, platform)
);
CREATE TABLE IF NOT EXISTS approval_messages (
  story_id INTEGER, chat_id TEXT, message_id INTEGER, message_ids TEXT NOT NULL DEFAULT '[]',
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
CREATE TABLE IF NOT EXISTS image_add_requests (
  user_id TEXT PRIMARY KEY, story_id INTEGER NOT NULL, chat_id TEXT NOT NULL, created_at INTEGER NOT NULL,
  image_paths TEXT NOT NULL DEFAULT '[]', replace INTEGER NOT NULL DEFAULT 0,
  target_indices TEXT NOT NULL DEFAULT '[]'
);
CREATE TABLE IF NOT EXISTS image_selection_requests (
  user_id TEXT PRIMARY KEY, story_id INTEGER NOT NULL, chat_id TEXT NOT NULL,
  action TEXT NOT NULL, selected_indices TEXT NOT NULL DEFAULT '[]'
);
CREATE TABLE IF NOT EXISTS visual_assets (
  id INTEGER PRIMARY KEY, story_id INTEGER NOT NULL, path TEXT NOT NULL, visual_type TEXT NOT NULL,
  provider TEXT NOT NULL, source_title TEXT, source_url TEXT, source_file_url TEXT,
  license_name TEXT, license_url TEXT, attribution TEXT, retrieved_at INTEGER NOT NULL,
  style TEXT, model TEXT, prompt TEXT, modifications TEXT NOT NULL,
  license_status TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'candidate',
  created_by TEXT, selected_at INTEGER, raw_path TEXT, source_date TEXT
);
CREATE INDEX IF NOT EXISTS visual_assets_story_idx ON visual_assets(story_id, id);
CREATE TABLE IF NOT EXISTS llm_request_usage (
  quota_day TEXT PRIMARY KEY, attempts INTEGER NOT NULL DEFAULT 0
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
        if "image_paths" not in story_columns:
            con.execute("ALTER TABLE stories ADD COLUMN image_paths TEXT")
        for column, definition in {
            "visual_asset_id": "INTEGER",
            "visual_type": "TEXT",
            "visual_credit": "TEXT",
            "visual_source_url": "TEXT",
            "visual_license": "TEXT",
            "visual_license_url": "TEXT",
        }.items():
            if column not in story_columns:
                con.execute(f"ALTER TABLE stories ADD COLUMN {column} {definition}")
        add_columns = {row["name"] for row in con.execute("PRAGMA table_info(image_add_requests)")}
        if "replace" not in add_columns:
            con.execute("ALTER TABLE image_add_requests ADD COLUMN replace INTEGER NOT NULL DEFAULT 0")
        if "target_indices" not in add_columns:
            con.execute("ALTER TABLE image_add_requests ADD COLUMN target_indices TEXT NOT NULL DEFAULT '[]'")
        approval_columns = {row["name"] for row in con.execute("PRAGMA table_info(approval_messages)")}
        if "message_ids" not in approval_columns:
            con.execute("ALTER TABLE approval_messages ADD COLUMN message_ids TEXT NOT NULL DEFAULT '[]'")
        visual_columns = {row["name"] for row in con.execute("PRAGMA table_info(visual_assets)")}
        if "raw_path" not in visual_columns:
            con.execute("ALTER TABLE visual_assets ADD COLUMN raw_path TEXT")
        if "source_date" not in visual_columns:
            con.execute("ALTER TABLE visual_assets ADD COLUMN source_date TEXT")


def now() -> float:
    return time.time()


def reserve_llm_request(quota_day: str, daily_limit: int) -> bool:
    with connect() as con:
        con.execute(
            "INSERT OR IGNORE INTO llm_request_usage (quota_day, attempts) VALUES (?, 0)",
            (quota_day,),
        )
        cur = con.execute(
            """UPDATE llm_request_usage SET attempts=attempts+1
               WHERE quota_day=? AND attempts < ?""",
            (quota_day, daily_limit),
        )
    return cur.rowcount == 1
