"""Telegram approval bot (long polling, plain Bot API)."""
import json
import logging
import time

import httpx

from . import publishers
from .config import Config, env
from .db import connect
from .post import preview_text

log = logging.getLogger(__name__)


def _api(method: str, **kw):
    r = httpx.post(f"https://api.telegram.org/bot{env('TELEGRAM_BOT_TOKEN')}/{method}", timeout=70, **kw)
    r.raise_for_status()
    return r.json()["result"]


def send_approval(story, cat) -> int:
    keyboard = {"inline_keyboard": [[
        {"text": "✅ Approve", "callback_data": f"ok:{story['id']}"},
        {"text": "❌ Reject", "callback_data": f"no:{story['id']}"},
    ]]}
    with open(story["image_path"], "rb") as f:
        res = _api("sendPhoto", data={
            "chat_id": env("TELEGRAM_ADMIN_CHAT_ID"),
            "caption": preview_text(story, cat),
            "parse_mode": "HTML",
            "reply_markup": json.dumps(keyboard),
        }, files={"photo": f})
    return res["message_id"]


def _safe(method: str, **kw):
    try:
        return _api(method, **kw)
    except Exception as e:
        log.warning("%s failed: %s", method, e)


def _handle_callback(cfg: Config, cb: dict):
    if str(cb["from"]["id"]) != env("TELEGRAM_ADMIN_CHAT_ID"):
        _safe("answerCallbackQuery", data={"callback_query_id": cb["id"], "text": "Not allowed"})
        return
    action, sid = cb["data"].split(":")
    sid = int(sid)
    with connect() as con:
        row = con.execute("SELECT status FROM stories WHERE id=?", (sid,)).fetchone()
        if not row or row["status"] != "pending":
            _safe("answerCallbackQuery", data={"callback_query_id": cb["id"], "text": "Already handled"})
            return
        con.execute("UPDATE stories SET status=? WHERE id=?", ("approved" if action == "ok" else "rejected", sid))
    msg = cb["message"]
    _safe("answerCallbackQuery", data={"callback_query_id": cb["id"], "text": "Publishing..." if action == "ok" else "Rejected"})
    if action == "no":
        _safe("deleteMessage", data={"chat_id": msg["chat"]["id"], "message_id": msg["message_id"]})
        return
    _safe("editMessageReplyMarkup", data={"chat_id": msg["chat"]["id"], "message_id": msg["message_id"],
                                          "reply_markup": json.dumps({"inline_keyboard": []})})
    results = publishers.publish_story(cfg, sid)
    summary = "\n".join(f"{p}: {r}" for p, r in results.items())
    _safe("sendMessage", data={"chat_id": msg["chat"]["id"], "text": f"Story {sid}\n{summary}"})


def poll_forever(cfg: Config):
    offset = 0
    while True:
        try:
            updates = _api("getUpdates", data={"offset": offset, "timeout": 50, "allowed_updates": json.dumps(["callback_query"])})
            for u in updates:
                offset = u["update_id"] + 1
                if "callback_query" in u:
                    try:
                        _handle_callback(cfg, u["callback_query"])
                    except Exception:
                        log.exception("callback failed")
        except Exception as e:
            log.warning("poll error: %s", e)
            time.sleep(5)
