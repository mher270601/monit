"""Telegram approval bot (long polling, plain Bot API)."""
import json
import logging
import os
import time
from datetime import date, datetime, timedelta
from io import BytesIO
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
from PIL import Image, ImageOps, UnidentifiedImageError

from . import publishers
from .config import IMAGE_DIR, Config, env
from .db import connect
from .post import preview_text
from .scheduling import ScheduleError, parse_local_datetime, reserve_schedule, slot_conflicts, slot_datetime

log = logging.getLogger(__name__)


def _api(method: str, **kw):
    r = httpx.post(f"https://api.telegram.org/bot{env('TELEGRAM_BOT_TOKEN')}/{method}", timeout=70, **kw)
    r.raise_for_status()
    return r.json()["result"]


def admin_chat_ids() -> list[str]:
    configured = env("TELEGRAM_ADMIN_CHAT_IDS") or env("TELEGRAM_ADMIN_CHAT_ID")
    chat_ids = list(dict.fromkeys(chat_id.strip() for chat_id in configured.split(",") if chat_id.strip()))
    if not chat_ids:
        raise RuntimeError("Set TELEGRAM_ADMIN_CHAT_IDS to one or more numeric Telegram user IDs")
    if any(not chat_id.lstrip("-").isdigit() for chat_id in chat_ids):
        raise ValueError("TELEGRAM_ADMIN_CHAT_IDS must contain comma-separated numeric Telegram user IDs")
    return chat_ids


def send_approval(story, cat) -> int:
    keyboard = {"inline_keyboard": [[
        {"text": "✏️ Edit text", "callback_data": f"edit:{story['id']}"},
        {"text": "🖼 Replace image", "callback_data": f"image:{story['id']}"},
    ], [
        {"text": "✅ Approve & publish now", "callback_data": f"ok:{story['id']}"},
        {"text": "🗓 Schedule", "callback_data": f"schedule:{story['id']}"},
    ], [
        {"text": "❌ Reject", "callback_data": f"no:{story['id']}"},
    ]]}
    sent = []
    for chat_id in admin_chat_ids():
        try:
            with open(story["image_path"], "rb") as f:
                res = _api("sendPhoto", data={
                    "chat_id": chat_id,
                    "caption": preview_text(story, cat),
                    "parse_mode": "HTML",
                    "reply_markup": json.dumps(keyboard),
                }, files={"photo": f})
            sent.append((chat_id, res["message_id"]))
        except httpx.HTTPError as e:
            status = e.response.status_code if isinstance(e, httpx.HTTPStatusError) else "request error"
            log.warning("Approval delivery failed for Telegram admin %s (HTTP %s)", chat_id, status)
    if not sent:
        raise RuntimeError("Could not deliver approval preview to any configured Telegram admin")
    with connect() as con:
        con.executemany(
            "INSERT OR REPLACE INTO approval_messages (story_id, chat_id, message_id) VALUES (?, ?, ?)",
            [(story["id"], chat_id, message_id) for chat_id, message_id in sent],
        )
    return sent[0][1]


def _safe(method: str, **kw):
    try:
        return _api(method, **kw)
    except Exception as e:
        log.warning("%s failed: %s", method, e)


def notify_admins(text: str):
    for chat_id in admin_chat_ids():
        _safe("sendMessage", data={"chat_id": chat_id, "text": text})


def _download_replacement_image(message: dict, story_id: int) -> str:
    photos = message.get("photo") or []
    if not photos:
        raise ValueError("Please send the replacement as a photo, not as a document.")
    file_info = _api("getFile", data={"file_id": photos[-1]["file_id"]})
    if int(file_info.get("file_size") or 0) > 20 * 1024 * 1024:
        raise ValueError("The replacement image must be 20 MB or smaller.")
    remote_path = file_info.get("file_path", "")
    if not remote_path or ".." in Path(remote_path).parts:
        raise ValueError("Telegram did not return a valid image file.")
    token = env("TELEGRAM_BOT_TOKEN")
    response = httpx.get(
        f"https://api.telegram.org/file/bot{token}/{remote_path}", timeout=60
    )
    response.raise_for_status()
    if len(response.content) > 20 * 1024 * 1024:
        raise ValueError("The replacement image must be 20 MB or smaller.")
    try:
        with Image.open(BytesIO(response.content)) as source:
            if source.format not in {"JPEG", "PNG", "WEBP"}:
                raise ValueError("Use a JPEG, PNG, or WebP image.")
            if source.width * source.height > 40_000_000:
                raise ValueError("The image dimensions are too large.")
            source.load()
            image = ImageOps.exif_transpose(source)
            image = image.convert("RGBA" if "A" in image.getbands() else "RGB")
            IMAGE_DIR.mkdir(parents=True, exist_ok=True)
            target = IMAGE_DIR / f"story_{story_id}_replacement.png"
            temporary = IMAGE_DIR / f".story_{story_id}_replacement.tmp.png"
            image.save(temporary, format="PNG")
            os.replace(temporary, target)
    except UnidentifiedImageError as e:
        raise ValueError("Telegram file is not a readable image.") from e
    except OSError as e:
        raise ValueError("Could not read the replacement image.") from e
    return str(target)


def _delete_approval_messages(story_id: int, current_message: dict, fallback_message_id: int | None):
    with connect() as con:
        messages = con.execute(
            "SELECT chat_id, message_id FROM approval_messages WHERE story_id=?", (story_id,)
        ).fetchall()
    if not messages:
        if current_message.get("message_id"):
            messages = [(current_message["chat"]["id"], current_message["message_id"])]
        if fallback_message_id:
            fallback = (admin_chat_ids()[0], fallback_message_id)
            if not any(str(chat_id) == str(fallback[0]) and message_id == fallback[1]
                       for chat_id, message_id in messages):
                messages.append(fallback)
    for approval in messages:
        _safe("deleteMessage", data={
            "chat_id": approval["chat_id"],
            "message_id": approval["message_id"],
        })


def _send_schedule_menu(cfg: Config, story_id: int, chat_id: int):
    zone = ZoneInfo(cfg.schedule_timezone)
    today = datetime.now(zone).date()
    keyboard = {"inline_keyboard": [
        [
            {"text": f"Today ({today:%b %d})", "callback_data": f"day:{story_id}:{today.isoformat()}"},
            {"text": f"Tomorrow ({today + timedelta(days=1):%b %d})",
             "callback_data": f"day:{story_id}:{(today + timedelta(days=1)).isoformat()}"},
        ],
        [{"text": "Custom date/time", "callback_data": f"custom:{story_id}"}],
    ]}
    _safe("sendMessage", data={
        "chat_id": chat_id,
        "text": f"Choose when to publish. Times use {cfg.schedule_timezone}.",
        "reply_markup": json.dumps(keyboard),
    })


def _send_slot_menu(cfg: Config, story_id: int, day_text: str, chat_id: int):
    try:
        day = date.fromisoformat(day_text)
    except ValueError:
        _safe("sendMessage", data={"chat_id": chat_id, "text": "Invalid schedule date. Start again from the post preview."})
        return
    keyboard = []
    status_lines = []
    available_buttons = []
    for slot in cfg.publishing_slots:
        when = slot_datetime(day, slot, cfg.schedule_timezone)
        if when <= int(time.time()):
            status_lines.append(f"{slot} — Past")
            continue
        conflicts = slot_conflicts(when, cfg.publish_to)
        if conflicts:
            conflict_labels = [
                f"{item['headline']} ({', '.join(item['platforms'])})" for item in conflicts
            ]
            status_lines.append(f"{slot} — Occupied: {'; '.join(conflict_labels)}")
            continue
        status_lines.append(f"{slot} — Available")
        available_buttons.append({
            "text": slot,
            "callback_data": f"slot:{story_id}:{day.isoformat()}:{slot.replace(':', '')}",
        })
    for idx in range(0, len(available_buttons), 2):
        keyboard.append(available_buttons[idx:idx + 2])
    keyboard.append([{"text": "Custom date/time", "callback_data": f"custom:{story_id}"}])
    _safe("sendMessage", data={
        "chat_id": chat_id,
        "text": f"Slots for {day.isoformat()} ({cfg.schedule_timezone}):\n" + "\n".join(status_lines),
        "reply_markup": json.dumps({"inline_keyboard": keyboard}),
    })


def _schedule_story(cfg: Config, story_id: int, scheduled_at: int, timezone: str,
                    user_id: str, chat_id: int, message: dict):
    try:
        reserve_schedule(story_id, scheduled_at, timezone, cfg.publish_to, user_id)
    except ScheduleError as e:
        _safe("sendMessage", data={"chat_id": chat_id, "text": str(e)})
        return False
    _delete_approval_messages(story_id, message, None)
    local_time = datetime.fromtimestamp(scheduled_at, ZoneInfo(timezone)).strftime("%Y-%m-%d %H:%M")
    notify_admins(f"Story {story_id} scheduled for {local_time} ({timezone}). It will publish automatically.")
    return True


def _handle_message(cfg: Config, message: dict):
    user_id = str(message.get("from", {}).get("id", ""))
    if user_id not in admin_chat_ids():
        return
    chat_id = message["chat"]["id"]
    text = (message.get("text") or "").strip()
    with connect() as con:
        edit_request = con.execute(
            "SELECT story_id, chat_id FROM edit_requests WHERE user_id=?", (user_id,)
        ).fetchone()
        image_request = con.execute(
            "SELECT story_id, chat_id FROM image_edit_requests WHERE user_id=?", (user_id,)
        ).fetchone()
        schedule_request = con.execute(
            "SELECT story_id, chat_id FROM schedule_requests WHERE user_id=?", (user_id,)
        ).fetchone()
    if text.lower() == "/cancel" and (
        (edit_request and str(chat_id) == str(edit_request["chat_id"]))
        or (image_request and str(chat_id) == str(image_request["chat_id"]))
        or (schedule_request and str(chat_id) == str(schedule_request["chat_id"]))
    ):
        with connect() as con:
            con.execute("DELETE FROM edit_requests WHERE user_id=?", (user_id,))
            con.execute("DELETE FROM image_edit_requests WHERE user_id=?", (user_id,))
            con.execute("DELETE FROM schedule_requests WHERE user_id=?", (user_id,))
        _safe("sendMessage", data={"chat_id": chat_id, "text": "Cancelled."})
        return
    if image_request and str(chat_id) == str(image_request["chat_id"]):
        try:
            image_path = _download_replacement_image(message, image_request["story_id"])
        except ValueError as e:
            _safe("sendMessage", data={"chat_id": chat_id, "text": str(e)})
            return
        except httpx.HTTPError:
            log.exception("Telegram image download failed for story %s", image_request["story_id"])
            _safe("sendMessage", data={"chat_id": chat_id, "text": "Could not download that image from Telegram. Please try again."})
            return
        with connect() as con:
            cur = con.execute(
                "UPDATE stories SET image_path=? WHERE id=? AND status='pending'",
                (image_path, image_request["story_id"]),
            )
            story = con.execute("SELECT * FROM stories WHERE id=?", (image_request["story_id"],)).fetchone()
            if cur.rowcount == 1:
                con.execute("DELETE FROM image_edit_requests WHERE user_id=?", (user_id,))
        if cur.rowcount != 1 or not story:
            _safe("sendMessage", data={"chat_id": chat_id, "text": "This post was already handled; the image was not applied."})
            return
        _delete_approval_messages(
            image_request["story_id"], {"chat": {"id": chat_id}}, story["approval_msg_id"]
        )
        with connect() as con:
            con.execute("DELETE FROM approval_messages WHERE story_id=?", (image_request["story_id"],))
            con.execute("UPDATE stories SET approval_msg_id=NULL WHERE id=?", (image_request["story_id"],))
        message_id = send_approval(story, cfg.category_by_id(story["category"]))
        with connect() as con:
            con.execute("UPDATE stories SET approval_msg_id=? WHERE id=?",
                        (message_id, image_request["story_id"]))
        notify_admins(f"Story {image_request['story_id']} image was replaced. Please review the updated preview.")
        return
    if edit_request and str(chat_id) == str(edit_request["chat_id"]):
        edited_text = text
        if not edited_text:
            _safe("sendMessage", data={"chat_id": chat_id, "text": "Please send the revised post as text."})
            return
        if len(edited_text) > 4000:
            _safe("sendMessage", data={"chat_id": chat_id, "text": "The edited text is too long. Limit it to 4,000 characters."})
            return
        with connect() as con:
            cur = con.execute(
                "UPDATE stories SET edited_text=? WHERE id=? AND status='pending'",
                (edited_text, edit_request["story_id"]),
            )
            con.execute("DELETE FROM edit_requests WHERE user_id=?", (user_id,))
            story = con.execute("SELECT * FROM stories WHERE id=?", (edit_request["story_id"],)).fetchone()
        if cur.rowcount != 1 or not story:
            _safe("sendMessage", data={"chat_id": chat_id, "text": "This post was already handled; the edit was not saved."})
            return
        _delete_approval_messages(
            edit_request["story_id"], {"chat": {"id": chat_id}}, story["approval_msg_id"]
        )
        cat = cfg.category_by_id(story["category"])
        message_id = send_approval(story, cat)
        with connect() as con:
            con.execute("UPDATE stories SET approval_msg_id=? WHERE id=?",
                        (message_id, edit_request["story_id"]))
        notify_admins(f"Story {edit_request['story_id']} was edited. Please review the updated preview.")
        return
    if not schedule_request or str(chat_id) != str(schedule_request["chat_id"]):
        return
    try:
        scheduled_at, timezone = parse_local_datetime(message.get("text", ""), cfg.schedule_timezone)
        completed = _schedule_story(
            cfg, schedule_request["story_id"], scheduled_at, timezone, user_id, chat_id,
            {"chat": {"id": chat_id}},
        )
    except ScheduleError as e:
        _safe("sendMessage", data={"chat_id": chat_id, "text": f"{e}\nExample: 2026-12-25 18:00 Asia/Yerevan"})
        return
    if completed:
        with connect() as con:
            con.execute("DELETE FROM schedule_requests WHERE user_id=?", (user_id,))


def _handle_callback(cfg: Config, cb: dict):
    if str(cb["from"]["id"]) not in admin_chat_ids():
        _safe("answerCallbackQuery", data={"callback_query_id": cb["id"], "text": "Not allowed"})
        return
    action = cb["data"].split(":", 1)[0]
    msg = cb["message"]
    user_id = str(cb["from"]["id"])
    chat_id = msg["chat"]["id"]
    if action == "schedule":
        sid = int(cb["data"].split(":")[1])
        with connect() as con:
            row = con.execute("SELECT status FROM stories WHERE id=?", (sid,)).fetchone()
        if not row or row["status"] != "pending":
            _safe("answerCallbackQuery", data={"callback_query_id": cb["id"], "text": "Already handled"})
            return
        _safe("answerCallbackQuery", data={"callback_query_id": cb["id"], "text": "Choose a schedule"})
        _send_schedule_menu(cfg, sid, chat_id)
        return
    if action == "edit":
        sid = int(cb["data"].split(":")[1])
        with connect() as con:
            row = con.execute("SELECT status FROM stories WHERE id=?", (sid,)).fetchone()
            if not row or row["status"] != "pending":
                _safe("answerCallbackQuery", data={"callback_query_id": cb["id"], "text": "Already handled"})
                return
            con.execute(
                "INSERT OR REPLACE INTO edit_requests (user_id, story_id, chat_id, created_at) VALUES (?, ?, ?, ?)",
                (user_id, sid, str(chat_id), int(time.time())),
            )
            con.execute("DELETE FROM image_edit_requests WHERE user_id=?", (user_id,))
            con.execute("DELETE FROM schedule_requests WHERE user_id=?", (user_id,))
        _safe("answerCallbackQuery", data={"callback_query_id": cb["id"], "text": "Send your revised post"})
        _safe("sendMessage", data={
            "chat_id": chat_id,
            "text": "Send the revised post text in one message. The source attribution and any required disclaimer will be added automatically. Send /cancel to stop editing.",
        })
        return
    if action == "image":
        sid = int(cb["data"].split(":")[1])
        with connect() as con:
            row = con.execute("SELECT status FROM stories WHERE id=?", (sid,)).fetchone()
            if not row or row["status"] != "pending":
                _safe("answerCallbackQuery", data={"callback_query_id": cb["id"], "text": "Already handled"})
                return
            con.execute(
                "INSERT OR REPLACE INTO image_edit_requests (user_id, story_id, chat_id, created_at) VALUES (?, ?, ?, ?)",
                (user_id, sid, str(chat_id), int(time.time())),
            )
            con.execute("DELETE FROM edit_requests WHERE user_id=?", (user_id,))
            con.execute("DELETE FROM schedule_requests WHERE user_id=?", (user_id,))
        _safe("answerCallbackQuery", data={"callback_query_id": cb["id"], "text": "Send the replacement photo"})
        _safe("sendMessage", data={
            "chat_id": chat_id,
            "text": "Send the replacement as a photo (JPEG, PNG, or WebP; up to 20 MB). The post stays pending and will be sent for review again. Send /cancel to stop.",
        })
        return
    if action == "day":
        _, story_id, day_text = cb["data"].split(":")
        _safe("answerCallbackQuery", data={"callback_query_id": cb["id"], "text": "Loading slots"})
        _send_slot_menu(cfg, int(story_id), day_text, chat_id)
        return
    if action == "custom":
        sid = int(cb["data"].split(":")[1])
        with connect() as con:
            row = con.execute("SELECT status FROM stories WHERE id=?", (sid,)).fetchone()
            if not row or row["status"] != "pending":
                _safe("answerCallbackQuery", data={"callback_query_id": cb["id"], "text": "Already handled"})
                return
            con.execute(
                "INSERT OR REPLACE INTO schedule_requests (user_id, story_id, chat_id, created_at) VALUES (?, ?, ?, ?)",
                (user_id, sid, str(chat_id), int(time.time())),
            )
            con.execute("DELETE FROM edit_requests WHERE user_id=?", (user_id,))
            con.execute("DELETE FROM image_edit_requests WHERE user_id=?", (user_id,))
        _safe("answerCallbackQuery", data={"callback_query_id": cb["id"], "text": "Send the date and time"})
        _safe("sendMessage", data={
            "chat_id": chat_id,
            "text": f"Send local date/time in {cfg.schedule_timezone}, for example "
                    f"2026-12-25 18:00. You may append another IANA timezone.",
        })
        return
    if action == "slot":
        _, story_id, day_text, slot_code = cb["data"].split(":")
        slot = f"{slot_code[:2]}:{slot_code[2:]}"
        try:
            scheduled_at = slot_datetime(date.fromisoformat(day_text), slot, cfg.schedule_timezone)
            completed = _schedule_story(
                cfg, int(story_id), scheduled_at, cfg.schedule_timezone, user_id, chat_id, msg
            )
        except (ScheduleError, ValueError) as e:
            _safe("sendMessage", data={"chat_id": chat_id, "text": str(e)})
            completed = False
        _safe("answerCallbackQuery", data={
            "callback_query_id": cb["id"],
            "text": "Scheduled" if completed else "Could not schedule",
        })
        return
    if action not in {"ok", "no"}:
        _safe("answerCallbackQuery", data={"callback_query_id": cb["id"], "text": "Unknown action"})
        return
    _, sid_text = cb["data"].split(":")
    sid = int(sid_text)
    with connect() as con:
        row = con.execute("SELECT status, approval_msg_id FROM stories WHERE id=?", (sid,)).fetchone()
        if not row or row["status"] != "pending":
            _safe("answerCallbackQuery", data={"callback_query_id": cb["id"], "text": "Already handled"})
            return
        status = "approved" if action == "ok" else "rejected"
        cur = con.execute("UPDATE stories SET status=? WHERE id=? AND status='pending'", (status, sid))
        if cur.rowcount != 1:
            _safe("answerCallbackQuery", data={"callback_query_id": cb["id"], "text": "Already handled"})
            return
    _safe("answerCallbackQuery", data={"callback_query_id": cb["id"], "text": "Publishing..." if action == "ok" else "Rejected"})
    _delete_approval_messages(sid, msg, row["approval_msg_id"])
    if action == "no":
        return
    results = publishers.publish_story(cfg, sid)
    summary = "\n".join(f"{p}: {r}" for p, r in results.items())
    notify_admins(f"Story {sid} — immediate publication results\n{summary}")


def poll_forever(cfg: Config):
    offset = 0
    while True:
        try:
            updates = _api("getUpdates", data={"offset": offset, "timeout": 50,
                                                 "allowed_updates": json.dumps(["callback_query", "message"])})
            for u in updates:
                offset = u["update_id"] + 1
                if "callback_query" in u:
                    try:
                        _handle_callback(cfg, u["callback_query"])
                    except Exception:
                        log.exception("callback failed")
                elif "message" in u:
                    try:
                        _handle_message(cfg, u["message"])
                    except Exception:
                        log.exception("message handler failed")
        except Exception as e:
            # httpx errors embed the request URL, which contains the bot token.
            log.warning("poll error: %s", str(e).replace(env("TELEGRAM_BOT_TOKEN"), "<bot-token>"))
            time.sleep(5)
