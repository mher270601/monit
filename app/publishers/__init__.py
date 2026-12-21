import logging

from ..config import Config
from ..db import connect, now
from . import platforms

log = logging.getLogger(__name__)
PLATFORMS = {
    "telegram": platforms.telegram,
    "x": platforms.x,
    "facebook": platforms.facebook,
    "instagram": platforms.instagram,
}


def publish_story(cfg: Config, story_id: int, destinations: list[str] | None = None) -> dict:
    """Publish to each configured platform once; failures on one platform don't block the others."""
    with connect() as con:
        story = con.execute("SELECT * FROM stories WHERE id=?", (story_id,)).fetchone()
    cat = cfg.category_by_id(story["category"])
    results = {}
    for name in destinations if destinations is not None else cfg.publish_to:
        with connect() as con:
            done = con.execute("SELECT 1 FROM posts WHERE story_id=? AND platform=? AND status='ok'",
                               (story_id, name)).fetchone()
        if done:
            results[name] = "already posted"
            continue
        try:
            res, status = PLATFORMS[name](story, cat), "ok"
        except Exception as e:
            log.exception("publish to %s failed", name)
            res, status = f"FAILED: {e}", "error"
        with connect() as con:
            con.execute("INSERT OR REPLACE INTO posts VALUES(?,?,?,?,?)", (story_id, name, status, res, now()))
        results[name] = res
    ok = all(not r.startswith("FAILED") for r in results.values())
    with connect() as con:
        con.execute("UPDATE stories SET status=? WHERE id=?", ("published" if ok else "failed", story_id))
    return results
