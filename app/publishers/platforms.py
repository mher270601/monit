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
                       data={"caption": build_text(story, cat, "facebook"), "access_token": env("FB_PAGE_TOKEN")},
                       files={"source": f})
    r.raise_for_status()
    return f"post {r.json().get('post_id') or r.json().get('id')}"


def _public_image_url(jpg, tok: str) -> str:
    """Public URL Instagram can download. Prefers PUBLIC_BASE_URL; otherwise hosts the image on the Page (unpublished photo)."""
    base = env("PUBLIC_BASE_URL").rstrip("/")
    if base:
        return f"{base}/{jpg.name}"
    with open(jpg, "rb") as f:
        up = httpx.post(f"{GRAPH}/{env('FB_PAGE_ID')}/photos", timeout=60,
                        data={"published": "false", "temporary": "true", "access_token": tok},
                        files={"source": f})
    up.raise_for_status()
    info = httpx.get(f"{GRAPH}/{up.json()['id']}", params={"fields": "images", "access_token": tok}, timeout=30)
    info.raise_for_status()
    return info.json()["images"][0]["source"]


def instagram(story, cat) -> str:
    import time
    from pathlib import Path

    from PIL import Image

    # The Instagram API only accepts JPEG.
    png = Path(story["image_path"])
    jpg = png.with_suffix(".jpg")
    Image.open(png).convert("RGB").save(jpg, quality=92)
    tok = env("FB_PAGE_TOKEN")
    image_url = _public_image_url(jpg, tok)
    caption = build_text(story, cat, "instagram")[:2200]
    c = httpx.post(f"{GRAPH}/{env('IG_USER_ID')}/media", timeout=60,
                   data={"image_url": image_url, "caption": caption, "access_token": tok})
    c.raise_for_status()
    container = c.json()["id"]
    for _ in range(10):
        st = httpx.get(f"{GRAPH}/{container}", params={"fields": "status_code", "access_token": tok}, timeout=30).json()
        if st.get("status_code") == "FINISHED":
            break
        if st.get("status_code") == "ERROR":
            raise RuntimeError("Instagram could not process the image")
        time.sleep(2)
    p = httpx.post(f"{GRAPH}/{env('IG_USER_ID')}/media_publish", timeout=60,
                   data={"creation_id": container, "access_token": tok})
    p.raise_for_status()
    return f"media {p.json()['id']}"
