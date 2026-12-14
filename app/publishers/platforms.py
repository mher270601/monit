import logging

import httpx

from ..config import env
from ..post import build_text

log = logging.getLogger(__name__)
GRAPH = "https://graph.facebook.com/v21.0"


def telegram(story, cat) -> str:
    with open(story["image_path"], "rb") as f:
        r = httpx.post(f"https://api.telegram.org/bot{env('TELEGRAM_BOT_TOKEN')}/sendPhoto", timeout=60,
                       data={"chat_id": env("TELEGRAM_CHANNEL"), "caption": build_text(story, cat),
                             "parse_mode": "HTML"},
                       files={"photo": f})
    r.raise_for_status()
    return f"message {r.json()['result']['message_id']}"


def x(story, cat) -> str:
    from .. import x_oauth

    return f"tweet {x_oauth.post(build_text(story, cat, 'x'), story['image_path'])}"


def facebook(story, cat) -> str:
    with open(story["image_path"], "rb") as f:
        r = httpx.post(f"{GRAPH}/{env('FB_PAGE_ID')}/photos", timeout=60,
                       data={"caption": build_text(story, cat), "access_token": env("FB_PAGE_TOKEN")},
                       files={"source": f})
    r.raise_for_status()
    return f"post {r.json().get('post_id') or r.json().get('id')}"


def instagram(story, cat) -> str:
    base = env("PUBLIC_BASE_URL").rstrip("/")
    if not base:
        raise RuntimeError("PUBLIC_BASE_URL is required for Instagram")
    from pathlib import Path

    from PIL import Image

    # The Instagram API only accepts JPEG.
    png = Path(story["image_path"])
    jpg = png.with_suffix(".jpg")
    Image.open(png).convert("RGB").save(jpg, quality=92)
    image_url = f"{base}/{jpg.name}"
    caption = build_text(story, cat, "instagram")[:2200]
    tok = env("FB_PAGE_TOKEN")
    c = httpx.post(f"{GRAPH}/{env('IG_USER_ID')}/media", timeout=60,
                   data={"image_url": image_url, "caption": caption, "access_token": tok})
    c.raise_for_status()
    p = httpx.post(f"{GRAPH}/{env('IG_USER_ID')}/media_publish", timeout=60,
                   data={"creation_id": c.json()["id"], "access_token": tok})
    p.raise_for_status()
    return f"media {p.json()['id']}"
