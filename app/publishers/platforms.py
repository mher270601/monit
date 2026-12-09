import logging

import httpx

from ..config import env
from ..post import build_text

log = logging.getLogger(__name__)
GRAPH = "https://graph.facebook.com/v21.0"


def telegram(story, cat) -> str:
    with open(story["image_path"], "rb") as f:
        r = httpx.post(f"https://api.telegram.org/bot{env('TELEGRAM_BOT_TOKEN')}/sendPhoto", timeout=60,
                       data={"chat_id": env("TELEGRAM_CHANNEL"), "caption": build_text(story, cat)[:1024]},
                       files={"photo": f})
    r.raise_for_status()
    return f"message {r.json()['result']['message_id']}"


def x(story, cat) -> str:
    import tweepy

    auth = tweepy.OAuth1UserHandler(env("X_API_KEY"), env("X_API_SECRET"), env("X_ACCESS_TOKEN"), env("X_ACCESS_SECRET"))
    media = tweepy.API(auth).media_upload(story["image_path"])
    client = tweepy.Client(consumer_key=env("X_API_KEY"), consumer_secret=env("X_API_SECRET"),
                           access_token=env("X_ACCESS_TOKEN"), access_token_secret=env("X_ACCESS_SECRET"))
    res = client.create_tweet(text=build_text(story, cat, "x"), media_ids=[media.media_id])
    return f"tweet {res.data['id']}"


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

    image_url = f"{base}/{Path(story['image_path']).name}"
    tok = env("FB_PAGE_TOKEN")
    c = httpx.post(f"{GRAPH}/{env('IG_USER_ID')}/media", timeout=60,
                   data={"image_url": image_url, "caption": build_text(story, cat), "access_token": tok})
    c.raise_for_status()
    p = httpx.post(f"{GRAPH}/{env('IG_USER_ID')}/media_publish", timeout=60,
                   data={"creation_id": c.json()["id"], "access_token": tok})
    p.raise_for_status()
    return f"media {p.json()['id']}"
