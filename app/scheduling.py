import json
import logging
import time
from datetime import date, datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .config import Config
from .db import connect
from .publishers import publish_story

log = logging.getLogger(__name__)


class ScheduleError(ValueError):
    pass


def parse_local_datetime(value: str, default_timezone: str) -> tuple[int, str]:
    parts = value.strip().split()
    if len(parts) not in (2, 3):
        raise ScheduleError("Use YYYY-MM-DD HH:MM, optionally followed by a timezone such as Asia/Yerevan.")
    try:
        local = datetime.strptime(f"{parts[0]} {parts[1]}", "%Y-%m-%d %H:%M")
    except ValueError as e:
        raise ScheduleError("Invalid date or time. Use YYYY-MM-DD HH:MM.") from e
    timezone = parts[2] if len(parts) == 3 else default_timezone
    try:
        zone = ZoneInfo(timezone)
    except ZoneInfoNotFoundError as e:
        raise ScheduleError(f"Unknown timezone: {timezone}") from e
    scheduled_at = int(local.replace(tzinfo=zone).timestamp())
    if scheduled_at <= int(time.time()):
        raise ScheduleError("Choose a date and time in the future.")
    return scheduled_at, timezone


def slot_datetime(day: date, slot: str, timezone: str) -> int:
    try:
        local = datetime.strptime(f"{day.isoformat()} {slot}", "%Y-%m-%d %H:%M")
        return int(local.replace(tzinfo=ZoneInfo(timezone)).timestamp())
    except (ValueError, ZoneInfoNotFoundError) as e:
        raise ScheduleError(f"Invalid slot or timezone: {slot} ({timezone})") from e


def slot_conflicts(scheduled_at: int, platforms: list[str]) -> list[dict]:
    with connect() as con:
        rows = con.execute(
            """SELECT s.story_id, s.platforms, st.headline
               FROM scheduled_posts s JOIN stories st ON st.id=s.story_id
               WHERE s.scheduled_at=? AND s.status IN ('scheduled', 'publishing', 'published')""",
            (scheduled_at,),
        ).fetchall()
    conflicts = []
    requested = set(platforms)
    for row in rows:
        overlapping = requested.intersection(json.loads(row["platforms"]))
        if overlapping:
            conflicts.append({"story_id": row["story_id"], "headline": row["headline"],
                              "platforms": sorted(overlapping)})
    return conflicts


def reserve_schedule(story_id: int, scheduled_at: int, timezone: str,
                     platforms: list[str], user_id: str) -> None:
    if not platforms:
        raise ScheduleError("No publishing destinations are configured.")
    if scheduled_at <= int(time.time()):
        raise ScheduleError("Choose a date and time in the future.")
    with connect() as con:
        story = con.execute("SELECT status FROM stories WHERE id=?", (story_id,)).fetchone()
        if not story or story["status"] != "pending":
            raise ScheduleError("This story is no longer waiting for approval.")
        rows = con.execute(
            """SELECT s.story_id, s.platforms, st.headline
               FROM scheduled_posts s JOIN stories st ON st.id=s.story_id
               WHERE s.scheduled_at=? AND s.status IN ('scheduled', 'publishing', 'published')""",
            (scheduled_at,),
        ).fetchall()
        requested = set(platforms)
        conflicts = [
            row for row in rows
            if requested.intersection(json.loads(row["platforms"]))
        ]
        if conflicts:
            blocked = set()
            headlines = []
            for conflict in conflicts:
                blocked.update(requested.intersection(json.loads(conflict["platforms"])))
                headlines.append(conflict["headline"])
            raise ScheduleError(
                f"That time is occupied on {', '.join(sorted(blocked))} "
                f"({'; '.join(headlines)}). "
                "Choose another time."
            )
        cur = con.execute("UPDATE stories SET status='scheduled' WHERE id=? AND status='pending'", (story_id,))
        if cur.rowcount != 1:
            raise ScheduleError("This story has already been handled.")
        con.execute(
            """INSERT INTO scheduled_posts
               (story_id, scheduled_at, timezone, platforms, status, created_by, created_at)
               VALUES (?, ?, ?, ?, 'scheduled', ?, ?)""",
            (story_id, scheduled_at, timezone, json.dumps(platforms), user_id, int(time.time())),
        )


def publish_due_posts(cfg: Config) -> list[tuple[int, dict]]:
    reports = []
    while True:
        with connect() as con:
            row = con.execute(
                """SELECT story_id, platforms FROM scheduled_posts
                   WHERE status='scheduled' AND scheduled_at<=? ORDER BY scheduled_at LIMIT 1""",
                (int(time.time()),),
            ).fetchone()
            if not row:
                break
            claimed = con.execute(
                "UPDATE scheduled_posts SET status='publishing' WHERE story_id=? AND status='scheduled'",
                (row["story_id"],),
            )
            if claimed.rowcount != 1:
                continue
        story_id = row["story_id"]
        try:
            platforms = json.loads(row["platforms"])
            results = publish_story(cfg, story_id, destinations=platforms)
            failed = any(str(result).startswith("FAILED") for result in results.values())
            with connect() as con:
                con.execute(
                    "UPDATE scheduled_posts SET status=?, error=? WHERE story_id=?",
                    ("failed" if failed else "published",
                     "\n".join(f"{p}: {r}" for p, r in results.items() if str(r).startswith("FAILED")) or None,
                     story_id),
                )
            reports.append((story_id, results))
        except Exception as e:
            log.exception("scheduled publishing failed for story %s", story_id)
            with connect() as con:
                con.execute("UPDATE scheduled_posts SET status='failed', error=? WHERE story_id=?",
                            (str(e)[:1000], story_id))
            reports.append((story_id, {"scheduler": f"FAILED: {e}"}))
    return reports
