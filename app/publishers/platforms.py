import logging
import json
import time
from contextlib import ExitStack
from pathlib import Path

import httpx
from PIL import Image

from ..config import env
from ..images import image_paths
from ..post import build_text

log = logging.getLogger(__name__)
GRAPH = "https://graph.facebook.com/v21.0"


def telegram(story, cat) -> str:
    paths = image_paths(story)
    if len(paths) == 1:
        with open(paths[0], "rb") as f:
            r = httpx.post(f"https://api.telegram.org/bot{env('TELEGRAM_BOT_TOKEN')}/sendPhoto", timeout=60,
                           data={"chat_id": env("TELEGRAM_CHANNEL"), "caption": build_text(story, cat),
                                 "parse_mode": "HTML"},
                           files={"photo": f})
        r.raise_for_status()
        return f"message {r.json()['result']['message_id']}"
    media = [{"type": "photo", "media": f"attach://photo{idx}"} for idx in range(len(paths))]
    media[0]["caption"] = build_text(story, cat)
    media[0]["parse_mode"] = "HTML"
    files = []
    with ExitStack() as stack:
        for idx, path in enumerate(paths):
            file = stack.enter_context(open(path, "rb"))
            files.append((f"photo{idx}", (Path(path).name, file, "image/png")))
        r = httpx.post(
            f"https://api.telegram.org/bot{env('TELEGRAM_BOT_TOKEN')}/sendMediaGroup",
            timeout=60,
            data={"chat_id": env("TELEGRAM_CHANNEL"), "media": json.dumps(media)},
            files=files,
        )
    r.raise_for_status()
    ids = [item["message_id"] for item in r.json()["result"]]
    return f"messages {', '.join(map(str, ids))}"


def x(story, cat) -> str:
    from .. import x_oauth

    return f"tweet {x_oauth.post(build_text(story, cat, 'x'), story['image_path'])}"


def facebook(story, cat) -> str:
    paths = image_paths(story)
    token = env("FB_PAGE_TOKEN")
    if len(paths) == 1:
        with open(paths[0], "rb") as f:
            r = httpx.post(f"{GRAPH}/{env('FB_PAGE_ID')}/photos", timeout=60,
                           data={"caption": build_text(story, cat, "facebook"), "access_token": token},
                           files={"source": f})
        r.raise_for_status()
        return f"post {r.json().get('post_id') or r.json().get('id')}"
    media_ids = []
    for path in paths:
        with open(path, "rb") as file:
            uploaded = httpx.post(
                f"{GRAPH}/{env('FB_PAGE_ID')}/photos",
                timeout=60,
                data={"published": "false", "access_token": token},
                files={"source": file},
            )
        uploaded.raise_for_status()
        media_ids.append(uploaded.json()["id"])
    data = {"message": build_text(story, cat, "facebook"), "access_token": token}
    for idx, media_id in enumerate(media_ids):
        data[f"attached_media[{idx}]"] = json.dumps({"media_fbid": media_id})
    published = httpx.post(f"{GRAPH}/{env('FB_PAGE_ID')}/feed", timeout=60, data=data)
    published.raise_for_status()
    return f"post {published.json()['id']}"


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
    tok = env("FB_PAGE_TOKEN")
    paths = image_paths(story)
    image_urls = []
    for path in paths:
        png = Path(path)
        jpg = png.with_suffix(".jpg")
        with Image.open(png) as image:
            image.convert("RGB").save(jpg, quality=92)
        image_urls.append(_public_image_url(jpg, tok))
    caption = build_text(story, cat, "instagram")[:2200]
    if len(image_urls) == 1:
        c = httpx.post(f"{GRAPH}/{env('IG_USER_ID')}/media", timeout=60,
                       data={"image_url": image_urls[0], "caption": caption, "access_token": tok})
        c.raise_for_status()
        container = c.json()["id"]
    else:
        children = []
        for image_url in image_urls:
            child = httpx.post(
                f"{GRAPH}/{env('IG_USER_ID')}/media",
                timeout=60,
                data={"image_url": image_url, "is_carousel_item": "true", "access_token": tok},
            )
            child.raise_for_status()
            child_id = child.json()["id"]
            _wait_for_container(child_id, tok)
            children.append(child_id)
        carousel = httpx.post(
            f"{GRAPH}/{env('IG_USER_ID')}/media",
            timeout=60,
            data={
                "media_type": "CAROUSEL",
                "children": ",".join(children),
                "caption": caption,
                "access_token": tok,
            },
        )
        carousel.raise_for_status()
        container = carousel.json()["id"]
    _wait_for_container(container, tok)
    p = httpx.post(f"{GRAPH}/{env('IG_USER_ID')}/media_publish", timeout=60,
                   data={"creation_id": container, "access_token": tok})
    p.raise_for_status()
    return f"media {p.json()['id']}"


def _wait_for_container(container_id: str, token: str):
    for _ in range(15):
        response = httpx.get(
            f"{GRAPH}/{container_id}",
            params={"fields": "status_code", "access_token": token},
            timeout=30,
        )
        response.raise_for_status()
        status = response.json().get("status_code")
        if status == "FINISHED":
            return
        if status == "ERROR":
            raise RuntimeError("Instagram could not process a carousel image")
        time.sleep(2)
    raise TimeoutError("Instagram media processing did not finish in time")
