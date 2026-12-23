"""Telegram approval bot (long polling, plain Bot API)."""
import json
import logging
import time
from contextlib import ExitStack
from datetime import date, datetime, timedelta
from io import BytesIO
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
from PIL import Image, ImageOps, UnidentifiedImageError

from . import publishers
from .config import Config, env
from .db import connect
from .images import MAX_IMAGES, image_paths, save_uploaded_image
from .llm import DailyQuotaExceeded
from .post import preview_text
from .scheduling import ScheduleError, parse_local_datetime, reserve_schedule, slot_conflicts, slot_datetime
from .visuals import (
    candidate_caption,
    clear_active_visual,
    create_story_graphic,
    find_commons_visuals,
    generate_illustration,
    select_visual,
)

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
        {"text": "🖼 Edit images", "callback_data": f"images:{story['id']}"},
        {"text": "🎨 Visuals", "callback_data": f"visuals:{story['id']}"},
    ], [
        {"text": "✅ Approve & publish now", "callback_data": f"ok:{story['id']}"},
        {"text": "🗓 Schedule", "callback_data": f"schedule:{story['id']}"},
    ], [
        {"text": "❌ Reject", "callback_data": f"no:{story['id']}"},
    ]]}
    sent = []
    for chat_id in admin_chat_ids():
        try:
            paths = image_paths(story)
            if len(paths) == 1:
                with open(paths[0], "rb") as f:
                    res = _api("sendPhoto", data={
                        "chat_id": chat_id,
                        "caption": preview_text(story, cat),
                        "parse_mode": "HTML",
                        "reply_markup": json.dumps(keyboard),
                    }, files={"photo": f})
                message_ids = [res["message_id"]]
            else:
                media = [{"type": "photo", "media": f"attach://photo{idx}"} for idx in range(len(paths))]
                files = []
                with ExitStack() as stack:
                    for idx, path in enumerate(paths):
                        file = stack.enter_context(open(path, "rb"))
                        files.append((f"photo{idx}", (Path(path).name, file, "image/png")))
                    album = _api("sendMediaGroup", data={
                        "chat_id": chat_id,
                        "media": json.dumps(media),
                    }, files=files)
                message_ids = [item["message_id"] for item in album]
                controls = _api("sendMessage", data={
                    "chat_id": chat_id,
                    "text": preview_text(story, cat),
                    "parse_mode": "HTML",
                    "reply_markup": json.dumps(keyboard),
                })
                message_ids.append(controls["message_id"])
            sent.append((chat_id, message_ids[-1], message_ids))
        except httpx.HTTPError as e:
            status = e.response.status_code if isinstance(e, httpx.HTTPStatusError) else "request error"
            log.warning("Approval delivery failed for Telegram admin %s (HTTP %s)", chat_id, status)
    if not sent:
        raise RuntimeError("Could not deliver approval preview to any configured Telegram admin")
    with connect() as con:
        con.executemany(
            """INSERT OR REPLACE INTO approval_messages
               (story_id, chat_id, message_id, message_ids) VALUES (?, ?, ?, ?)""",
            [(story["id"], chat_id, message_id, json.dumps(message_ids))
             for chat_id, message_id, message_ids in sent],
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
            has_alpha = "A" in image.getbands() or "transparency" in image.info
            image = image.convert("RGBA" if has_alpha else "RGB")
            target = save_uploaded_image(image, story_id)
    except UnidentifiedImageError as e:
        raise ValueError("Telegram file is not a readable image.") from e
    except OSError as e:
        raise ValueError("Could not read the replacement image.") from e
    return target


def _delete_approval_messages(story_id: int, current_message: dict, fallback_message_id: int | None):
    with connect() as con:
        messages = con.execute(
            "SELECT chat_id, message_id, message_ids FROM approval_messages WHERE story_id=?", (story_id,)
        ).fetchall()
    if not messages:
        if current_message.get("message_id"):
            messages = [{"chat_id": current_message["chat"]["id"],
                         "message_id": current_message["message_id"],
                         "message_ids": json.dumps([current_message["message_id"]])}]
        if fallback_message_id:
            fallback = (admin_chat_ids()[0], fallback_message_id)
            if not any(str(item["chat_id"]) == str(fallback[0]) and item["message_id"] == fallback[1]
                       for item in messages):
                messages.append({"chat_id": fallback[0], "message_id": fallback[1],
                                 "message_ids": json.dumps([fallback[1]])})
    for approval in messages:
        try:
            ids = json.loads(approval["message_ids"] or "[]")
        except (TypeError, json.JSONDecodeError):
            ids = []
        if not ids:
            ids = [approval["message_id"]]
        if len(ids) == 1:
            _safe("deleteMessage", data={"chat_id": approval["chat_id"], "message_id": ids[0]})
        else:
            _safe("deleteMessages", data={"chat_id": approval["chat_id"], "message_ids": json.dumps(ids)})


def _refresh_approval_preview(cfg: Config, story_id: int, story, chat_id: int, notice: str):
    _delete_approval_messages(
        story_id, {"chat": {"id": chat_id}}, story["approval_msg_id"]
    )
    with connect() as con:
        con.execute("DELETE FROM approval_messages WHERE story_id=?", (story_id,))
        con.execute("UPDATE stories SET approval_msg_id=NULL WHERE id=?", (story_id,))
    message_id = send_approval(story, cfg.category_by_id(story["category"]))
    with connect() as con:
        con.execute("UPDATE stories SET approval_msg_id=? WHERE id=?", (message_id, story_id))
    notify_admins(notice)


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


def _image_selection_keyboard(story_id: int, paths: list[str], action: str, selected: list[int]) -> dict:
    label = "Replace" if action == "replace" else "Remove"
    buttons = [
        {
            "text": f"{'✅ ' if index in selected else ''}{label} #{index + 1}",
            "callback_data": f"imgsel:{story_id}:{action}:{index}",
        }
        for index in range(len(paths))
    ]
    rows = [buttons[index:index + 2] for index in range(0, len(buttons), 2)]
    action_label = "Replace selected" if action == "replace" else "Remove selected"
    rows.append([
        {"text": action_label, "callback_data": f"imgapply:{story_id}"},
        {"text": "Cancel", "callback_data": f"imgcancel:{story_id}"},
    ])
    return {"inline_keyboard": rows}


def _visual_menu(story_id: int) -> dict:
    return {"inline_keyboard": [
        [{"text": "Find licensed photos (Wikimedia Commons)", "callback_data": f"vissearch:{story_id}:0"}],
        [{"text": "Create story-specific graphic", "callback_data": f"vislocal:{story_id}"}],
        [
            {"text": "Generate editorial collage", "callback_data": f"visgen:{story_id}:editorial"},
            {"text": "Generate schematic", "callback_data": f"visgen:{story_id}:schematic"},
        ],
        [{"text": "Generate abstract illustration", "callback_data": f"visgen:{story_id}:abstract"}],
    ]}


def _visual_candidate_actions(asset: dict, more_offset: int | None = None) -> dict:
    story_id = asset["story_id"]
    asset_id = asset["id"]
    if asset["visual_type"] == "licensed_image_candidate":
        rows = [
            [{"text": "Use as authentic photo", "callback_data": f"visuse:{story_id}:{asset_id}:authentic_photo"}],
            [{"text": "Use as archival image", "callback_data": f"visuse:{story_id}:{asset_id}:archival_image"}],
        ]
    else:
        rows = [[{
            "text": "Use illustration",
            "callback_data": f"visuse:{story_id}:{asset_id}:editorial_illustration",
        }]]
    if more_offset is not None:
        rows.append([{
            "text": "More Commons results",
            "callback_data": f"vismore:{story_id}:{more_offset}",
        }])
    return {"inline_keyboard": rows}


def _send_visual_candidates(assets: list[dict], chat_id: int, more_offset: int | None = None):
    for asset in assets:
        with open(asset["path"], "rb") as image_file:
            _api("sendPhoto", data={"chat_id": chat_id}, files={"photo": image_file})
        _api("sendMessage", data={
            "chat_id": chat_id,
            "text": candidate_caption(asset),
            "reply_markup": json.dumps(_visual_candidate_actions(asset, more_offset)),
        })


def _handle_message(cfg: Config, message: dict):
    user_id = str(message.get("from", {}).get("id", ""))
    if user_id not in admin_chat_ids():
        return
    chat_id = message["chat"]["id"]
    text = (message.get("text") or "").strip()
    with connect() as con:
        image_add_request = con.execute(
            "SELECT story_id, chat_id, image_paths, replace, target_indices FROM image_add_requests WHERE user_id=?",
            (user_id,),
        ).fetchone()
        edit_request = con.execute(
            "SELECT story_id, chat_id FROM edit_requests WHERE user_id=?", (user_id,)
        ).fetchone()
        image_request = con.execute(
            "SELECT story_id, chat_id FROM image_edit_requests WHERE user_id=?", (user_id,)
        ).fetchone()
        image_selection_request = con.execute(
            "SELECT story_id, chat_id FROM image_selection_requests WHERE user_id=?", (user_id,)
        ).fetchone()
        schedule_request = con.execute(
            "SELECT story_id, chat_id FROM schedule_requests WHERE user_id=?", (user_id,)
        ).fetchone()
    if text.lower() == "/cancel" and (
        (edit_request and str(chat_id) == str(edit_request["chat_id"]))
        or (image_request and str(chat_id) == str(image_request["chat_id"]))
        or (image_add_request and str(chat_id) == str(image_add_request["chat_id"]))
        or (image_selection_request and str(chat_id) == str(image_selection_request["chat_id"]))
        or (schedule_request and str(chat_id) == str(schedule_request["chat_id"]))
    ):
        for staged_path in json.loads(image_add_request["image_paths"] or "[]") if image_add_request else []:
            Path(staged_path).unlink(missing_ok=True)
        with connect() as con:
            con.execute("DELETE FROM edit_requests WHERE user_id=?", (user_id,))
            con.execute("DELETE FROM image_edit_requests WHERE user_id=?", (user_id,))
            con.execute("DELETE FROM image_add_requests WHERE user_id=?", (user_id,))
            con.execute("DELETE FROM image_selection_requests WHERE user_id=?", (user_id,))
            con.execute("DELETE FROM schedule_requests WHERE user_id=?", (user_id,))
        _safe("sendMessage", data={"chat_id": chat_id, "text": "Cancelled."})
        return
    if image_add_request and str(chat_id) == str(image_add_request["chat_id"]):
        if text.lower() == "/done":
            staged_paths = json.loads(image_add_request["image_paths"] or "[]")
            if not staged_paths:
                _safe("sendMessage", data={"chat_id": chat_id, "text": "No images received. Send photos first, or use /cancel."})
                return
            target_indices = json.loads(image_add_request["target_indices"] or "[]")
            if target_indices and len(staged_paths) != len(target_indices):
                _safe("sendMessage", data={
                    "chat_id": chat_id,
                    "text": f"Send exactly {len(target_indices)} replacement photos in the selected order; received {len(staged_paths)}. Send more photos or /cancel.",
                })
                return
            with connect() as con:
                story = con.execute(
                    "SELECT * FROM stories WHERE id=? AND status='pending'",
                    (image_add_request["story_id"],),
                ).fetchone()
                if not story:
                    con.execute("DELETE FROM image_add_requests WHERE user_id=?", (user_id,))
                    _safe("sendMessage", data={"chat_id": chat_id, "text": "This post was already handled; images were not added."})
                    return
                current = [] if image_add_request["replace"] else image_paths(story)
                if target_indices:
                    if any(index < 0 or index >= len(current) for index in target_indices):
                        con.execute("DELETE FROM image_add_requests WHERE user_id=?", (user_id,))
                        _safe("sendMessage", data={
                            "chat_id": chat_id,
                            "text": "The image list changed while you were editing. Please start the replacement again.",
                        })
                        return
                    combined = list(current)
                    for index, path in zip(target_indices, staged_paths):
                        combined[index] = path
                    removed_paths = [current[index] for index in target_indices]
                else:
                    combined = current + [path for path in staged_paths if path not in current]
                    removed_paths = current if image_add_request["replace"] else []
                if len(combined) > MAX_IMAGES:
                    _safe("sendMessage", data={"chat_id": chat_id, "text": f"A post can have at most {MAX_IMAGES} images."})
                    return
                if image_add_request["replace"] or target_indices:
                    if image_add_request["replace"] or (target_indices and 0 in target_indices):
                        clear_active_visual(con, image_add_request["story_id"])
                    con.execute(
                        "UPDATE stories SET image_path=?, image_paths=? WHERE id=? AND status='pending'",
                        (combined[0], json.dumps(combined[1:]), image_add_request["story_id"]),
                    )
                else:
                    con.execute(
                        "UPDATE stories SET image_paths=? WHERE id=? AND status='pending'",
                        (json.dumps(combined[1:]), image_add_request["story_id"]),
                    )
                con.execute("DELETE FROM image_add_requests WHERE user_id=?", (user_id,))
                story = con.execute("SELECT * FROM stories WHERE id=?", (image_add_request["story_id"],)).fetchone()
            for path in removed_paths:
                if path not in combined:
                    Path(path).unlink(missing_ok=True)
            _refresh_approval_preview(
                cfg, image_add_request["story_id"], story, chat_id,
                (
                    f"Selected images replaced in story {image_add_request['story_id']}. Please review the updated preview."
                    if target_indices else
                    f"Images {'replaced' if image_add_request['replace'] else 'added'} to story {image_add_request['story_id']}. Please review the updated preview."
                ),
            )
            return
        if not message.get("photo"):
            _safe("sendMessage", data={"chat_id": chat_id, "text": "Send a photo, or send /done when finished."})
            return
        staged_paths = json.loads(image_add_request["image_paths"] or "[]")
        with connect() as con:
            story = con.execute(
                "SELECT * FROM stories WHERE id=? AND status='pending'",
                (image_add_request["story_id"],),
            ).fetchone()
        if not story:
            _safe("sendMessage", data={"chat_id": chat_id, "text": "This post was already handled; no images were added."})
            return
        target_indices = json.loads(image_add_request["target_indices"] or "[]")
        existing_count = 0 if image_add_request["replace"] else len(image_paths(story))
        if target_indices and len(staged_paths) >= len(target_indices):
            _safe("sendMessage", data={"chat_id": chat_id, "text": "All selected images have replacements. Send /done to apply them, or /cancel to discard."})
            return
        if not target_indices and existing_count + len(staged_paths) >= MAX_IMAGES:
            _safe("sendMessage", data={"chat_id": chat_id, "text": f"A post can have at most {MAX_IMAGES} images."})
            return
        try:
            image_path = _download_replacement_image(message, image_add_request["story_id"])
        except ValueError as e:
            _safe("sendMessage", data={"chat_id": chat_id, "text": str(e)})
            return
        except httpx.HTTPError:
            log.exception("Telegram image download failed for story %s", image_add_request["story_id"])
            _safe("sendMessage", data={"chat_id": chat_id, "text": "Could not download that image from Telegram. Please try again."})
            return
        staged_paths.append(image_path)
        with connect() as con:
            con.execute(
                "UPDATE image_add_requests SET image_paths=? WHERE user_id=?",
                (json.dumps(staged_paths), user_id),
            )
        if target_indices and len(staged_paths) == len(target_indices):
            receipt = (
                f"Received replacement {len(staged_paths)} of {len(target_indices)}. "
                "All selected images are covered; send /done to apply them."
            )
        elif target_indices:
            receipt = (
                f"Received replacement {len(staged_paths)} of {len(target_indices)}. "
                "Send the next photo, then /done when all have arrived."
            )
        else:
            receipt = f"Received image {existing_count + len(staged_paths)} of {MAX_IMAGES}. Send more photos, then /done to update the preview."
        _safe("sendMessage", data={
            "chat_id": chat_id,
            "text": receipt,
        })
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
            clear_active_visual(con, image_request["story_id"])
            cur = con.execute(
                "UPDATE stories SET image_path=?, image_paths='[]' WHERE id=? AND status='pending'",
                (image_path, image_request["story_id"]),
            )
            story = con.execute("SELECT * FROM stories WHERE id=?", (image_request["story_id"],)).fetchone()
            if cur.rowcount == 1:
                con.execute("DELETE FROM image_edit_requests WHERE user_id=?", (user_id,))
        if cur.rowcount != 1 or not story:
            _safe("sendMessage", data={"chat_id": chat_id, "text": "This post was already handled; the image was not applied."})
            return
        _refresh_approval_preview(
            cfg, image_request["story_id"], story, chat_id,
            f"Story {image_request['story_id']} image was replaced. Please review the updated preview.",
        )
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
        _refresh_approval_preview(
            cfg, edit_request["story_id"], story, chat_id,
            f"Story {edit_request['story_id']} was edited. Please review the updated preview.",
        )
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
    if action not in {"selectreplace", "selectremove", "imgsel", "imgapply", "imgcancel"}:
        with connect() as con:
            con.execute("DELETE FROM image_selection_requests WHERE user_id=?", (user_id,))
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
    if action == "images":
        sid = int(cb["data"].split(":")[1])
        with connect() as con:
            row = con.execute("SELECT * FROM stories WHERE id=? AND status='pending'", (sid,)).fetchone()
        if not row:
            _safe("answerCallbackQuery", data={"callback_query_id": cb["id"], "text": "Already handled"})
            return
        _safe("answerCallbackQuery", data={"callback_query_id": cb["id"], "text": "Choose an image action"})
        keyboard = [[
            {"text": "➕ Add images", "callback_data": f"addimages:{sid}"},
            {"text": "🔄 Replace all images", "callback_data": f"replaceimages:{sid}"},
        ], [
            {"text": "🔁 Replace images", "callback_data": f"selectreplace:{sid}"},
            {"text": "🗑 Remove images", "callback_data": f"selectremove:{sid}"},
        ]]
        _safe("sendMessage", data={
            "chat_id": chat_id,
            "text": "Edit images (numbers follow the album order):",
            "reply_markup": json.dumps({"inline_keyboard": keyboard}),
        })
        return
    if action == "visuals":
        sid = int(cb["data"].split(":")[1])
        with connect() as con:
            row = con.execute(
                "SELECT status FROM stories WHERE id=?", (sid,)
            ).fetchone()
        if not row or row["status"] != "pending":
            _safe("answerCallbackQuery", data={"callback_query_id": cb["id"], "text": "Already handled"})
            return
        _safe("answerCallbackQuery", data={"callback_query_id": cb["id"], "text": "Choose a visual"})
        _safe("sendMessage", data={
            "chat_id": chat_id,
            "text": (
                "Choose a visual source. Candidates are previews only; the active image changes only "
                "after you select one. Check photo relevance before using it. Gemini illustrations "
                "are conceptual, not documentary evidence."
            ),
            "reply_markup": json.dumps(_visual_menu(sid)),
        })
        return
    if action in {"vissearch", "vismore", "visgen", "vislocal"}:
        parts = cb["data"].split(":")
        sid_text = parts[1]
        choice = parts[2] if len(parts) > 2 else ""
        sid = int(sid_text)
        with connect() as con:
            story = con.execute(
                "SELECT * FROM stories WHERE id=? AND status='pending'", (sid,)
            ).fetchone()
        if not story:
            _safe("answerCallbackQuery", data={"callback_query_id": cb["id"], "text": "Already handled"})
            return
        _safe("answerCallbackQuery", data={
            "callback_query_id": cb["id"],
            "text": (
                "Searching Commons..." if action in {"vissearch", "vismore"}
                else "Creating story graphic..." if action == "vislocal"
                else "Generating preview..."
            ),
        })
        try:
            if action == "vislocal":
                assets = [create_story_graphic(story, user_id)]
                more_offset = None
            elif action == "visgen":
                assets = [generate_illustration(cfg, story, choice, user_id)]
                more_offset = None
            else:
                offset = 0 if action == "vissearch" else int(choice)
                assets = find_commons_visuals(story, offset, user_id)
                if not assets:
                    _safe("sendMessage", data={
                        "chat_id": chat_id,
                        "text": "No Commons images with clear reusable licensing were found. The active image is unchanged.",
                    })
                    return
                more_offset = offset + 8
        except DailyQuotaExceeded as e:
            log.info("Visual generation stopped by the Gemini daily budget: %s", e)
            _safe("sendMessage", data={
                "chat_id": chat_id,
                "text": "The Gemini daily request budget is exhausted. The active image is unchanged.",
            })
            return
        except httpx.HTTPStatusError as e:
            log.warning("Visual provider returned HTTP %s for story %s", e.response.status_code, sid)
            if e.response.status_code == 429:
                message_text = "The visual provider is rate-limiting requests. Try again later; the active image is unchanged."
            elif e.response.status_code in {401, 403}:
                message_text = "The visual provider denied access. Check the API key and Gemini paid-tier/model access; the active image is unchanged."
            else:
                message_text = f"The visual provider returned HTTP {e.response.status_code}. The active image is unchanged."
            _safe("sendMessage", data={"chat_id": chat_id, "text": message_text})
            return
        except (httpx.HTTPError, RuntimeError, ValueError) as e:
            log.exception("Visual candidate request failed for story %s", sid)
            _safe("sendMessage", data={
                "chat_id": chat_id,
                "text": f"Could not prepare visual candidates ({str(e)[:160]}). The active image is unchanged.",
            })
            return
        try:
            _send_visual_candidates(assets, chat_id, more_offset)
        except (httpx.HTTPError, OSError) as e:
            log.exception("Could not deliver visual candidates to Telegram for story %s", sid)
            _safe("sendMessage", data={
                "chat_id": chat_id,
                "text": f"Could not send the visual preview to Telegram ({type(e).__name__}). The active image is unchanged.",
            })
        return
    if action == "visuse":
        _, sid_text, asset_text, visual_type = cb["data"].split(":")
        sid, asset_id = int(sid_text), int(asset_text)
        try:
            selected = select_visual(sid, asset_id, user_id, visual_type)
        except (OSError, ValueError) as e:
            log.exception("Could not activate visual asset %s for story %s", asset_id, sid)
            _safe("answerCallbackQuery", data={
                "callback_query_id": cb["id"], "text": "Visual could not be activated",
            })
            _safe("sendMessage", data={
                "chat_id": chat_id,
                "text": f"Could not activate this visual ({type(e).__name__}); the active image is unchanged.",
            })
            return
        if not selected:
            _safe("answerCallbackQuery", data={
                "callback_query_id": cb["id"], "text": "Candidate expired or not eligible",
            })
            return
        _safe("answerCallbackQuery", data={"callback_query_id": cb["id"], "text": "Visual selected"})
        _safe("editMessageReplyMarkup", data={
            "chat_id": chat_id,
            "message_id": msg["message_id"],
            "reply_markup": json.dumps({"inline_keyboard": []}),
        })
        with connect() as con:
            story = con.execute("SELECT * FROM stories WHERE id=?", (sid,)).fetchone()
        _refresh_approval_preview(
            cfg, sid, story, chat_id,
            f"Visual selected for story {sid}. Review the updated preview before approval.",
        )
        return
    if action in ("selectreplace", "selectremove"):
        sid = int(cb["data"].split(":")[1])
        selection_action = "replace" if action == "selectreplace" else "remove"
        with connect() as con:
            row = con.execute("SELECT * FROM stories WHERE id=? AND status='pending'", (sid,)).fetchone()
            if not row:
                _safe("answerCallbackQuery", data={"callback_query_id": cb["id"], "text": "Already handled"})
                return
            con.execute(
                """INSERT OR REPLACE INTO image_selection_requests
                   (user_id, story_id, chat_id, action, selected_indices) VALUES (?, ?, ?, ?, '[]')""",
                (user_id, sid, str(chat_id), selection_action),
            )
            con.execute("DELETE FROM image_add_requests WHERE user_id=?", (user_id,))
            con.execute("DELETE FROM image_edit_requests WHERE user_id=?", (user_id,))
            con.execute("DELETE FROM edit_requests WHERE user_id=?", (user_id,))
            con.execute("DELETE FROM schedule_requests WHERE user_id=?", (user_id,))
        paths = image_paths(row)
        _safe("answerCallbackQuery", data={"callback_query_id": cb["id"], "text": "Select images"})
        _safe("sendMessage", data={
            "chat_id": chat_id,
            "text": (
                "Select the images to replace. Replacement photos must be sent in the same order as selected:"
                if selection_action == "replace" else
                "Select the images to remove. At least one image must remain:"
            ),
            "reply_markup": json.dumps(_image_selection_keyboard(sid, paths, selection_action, [])),
        })
        return
    if action == "imgsel":
        _, sid_text, selection_action, index_text = cb["data"].split(":")
        sid, index = int(sid_text), int(index_text)
        with connect() as con:
            request = con.execute(
                "SELECT * FROM image_selection_requests WHERE user_id=?", (user_id,)
            ).fetchone()
            row = con.execute("SELECT * FROM stories WHERE id=? AND status='pending'", (sid,)).fetchone()
            if (
                not request or request["story_id"] != sid
                or str(chat_id) != str(request["chat_id"])
                or request["action"] != selection_action
                or not row
            ):
                _safe("answerCallbackQuery", data={"callback_query_id": cb["id"], "text": "Selection expired"})
                return
            paths = image_paths(row)
            if index < 0 or index >= len(paths):
                _safe("answerCallbackQuery", data={"callback_query_id": cb["id"], "text": "Image not found"})
                return
            selected = json.loads(request["selected_indices"] or "[]")
            if index in selected:
                selected.remove(index)
            else:
                selected.append(index)
            selected.sort()
            con.execute(
                "UPDATE image_selection_requests SET selected_indices=? WHERE user_id=?",
                (json.dumps(selected), user_id),
            )
        _safe("answerCallbackQuery", data={"callback_query_id": cb["id"], "text": "Selection updated"})
        _safe("editMessageReplyMarkup", data={
            "chat_id": chat_id,
            "message_id": msg["message_id"],
            "reply_markup": json.dumps(_image_selection_keyboard(sid, paths, selection_action, selected)),
        })
        return
    if action == "imgcancel":
        sid = int(cb["data"].split(":")[1])
        with connect() as con:
            con.execute(
                "DELETE FROM image_selection_requests WHERE user_id=? AND story_id=?",
                (user_id, sid),
            )
        _safe("answerCallbackQuery", data={"callback_query_id": cb["id"], "text": "Selection cancelled"})
        _safe("editMessageReplyMarkup", data={
            "chat_id": chat_id,
            "message_id": msg["message_id"],
            "reply_markup": json.dumps({"inline_keyboard": []}),
        })
        return
    if action == "imgapply":
        sid = int(cb["data"].split(":")[1])
        with connect() as con:
            request = con.execute(
                "SELECT * FROM image_selection_requests WHERE user_id=?", (user_id,)
            ).fetchone()
            row = con.execute("SELECT * FROM stories WHERE id=? AND status='pending'", (sid,)).fetchone()
            if (
                not request or request["story_id"] != sid
                or str(chat_id) != str(request["chat_id"]) or not row
            ):
                _safe("answerCallbackQuery", data={"callback_query_id": cb["id"], "text": "Selection expired"})
                return
            selected = json.loads(request["selected_indices"] or "[]")
            current = image_paths(row)
            if not selected:
                _safe("answerCallbackQuery", data={"callback_query_id": cb["id"], "text": "Select at least one image"})
                return
            if any(index < 0 or index >= len(current) for index in selected):
                con.execute("DELETE FROM image_selection_requests WHERE user_id=?", (user_id,))
                _safe("answerCallbackQuery", data={"callback_query_id": cb["id"], "text": "The image list changed"})
                return
            if request["action"] == "replace":
                con.execute(
                    """INSERT OR REPLACE INTO image_add_requests
                       (user_id, story_id, chat_id, created_at, image_paths, replace, target_indices)
                       VALUES (?, ?, ?, ?, '[]', 0, ?)""",
                    (user_id, sid, str(chat_id), int(time.time()), json.dumps(selected)),
                )
                prompt = (
                    f"Send exactly {len(selected)} replacement photos, in the selected order. "
                    "Send /done when all have arrived, or /cancel to discard."
                )
            else:
                if len(selected) >= len(current):
                    _safe("answerCallbackQuery", data={"callback_query_id": cb["id"], "text": "Keep at least one image"})
                    return
                removed = [path for index, path in enumerate(current) if index in selected]
                remaining = [path for index, path in enumerate(current) if index not in selected]
                if 0 in selected:
                    clear_active_visual(con, sid)
                con.execute(
                    "UPDATE stories SET image_path=?, image_paths=? WHERE id=? AND status='pending'",
                    (remaining[0], json.dumps(remaining[1:]), sid),
                )
                con.execute("DELETE FROM image_selection_requests WHERE user_id=?", (user_id,))
                row = con.execute("SELECT * FROM stories WHERE id=?", (sid,)).fetchone()
                prompt = f"Selected images removed from story {sid}. Please review the updated preview."
        _safe("answerCallbackQuery", data={"callback_query_id": cb["id"], "text": "Selection applied"})
        _safe("editMessageReplyMarkup", data={
            "chat_id": chat_id,
            "message_id": msg["message_id"],
            "reply_markup": json.dumps({"inline_keyboard": []}),
        })
        if request["action"] == "replace":
            with connect() as con:
                con.execute("DELETE FROM image_selection_requests WHERE user_id=?", (user_id,))
            _safe("sendMessage", data={"chat_id": chat_id, "text": prompt})
            return
        for path in removed:
            if path not in remaining:
                Path(path).unlink(missing_ok=True)
        _refresh_approval_preview(cfg, sid, row, chat_id, prompt)
        return
    if action == "rmimg":
        _, sid_text, index_text = cb["data"].split(":")
        sid, index = int(sid_text), int(index_text)
        with connect() as con:
            row = con.execute("SELECT * FROM stories WHERE id=? AND status='pending'", (sid,)).fetchone()
            if not row:
                _safe("answerCallbackQuery", data={"callback_query_id": cb["id"], "text": "Already handled"})
                return
            current = image_paths(row)
            if len(current) < 2 or index >= len(current):
                _safe("answerCallbackQuery", data={"callback_query_id": cb["id"], "text": "Cannot remove that image"})
                return
            removed = current.pop(index)
            if index == 0:
                clear_active_visual(con, sid)
            con.execute(
                "UPDATE stories SET image_path=?, image_paths=? WHERE id=?",
                (current[0], json.dumps(current[1:]), sid),
            )
            story = con.execute("SELECT * FROM stories WHERE id=?", (sid,)).fetchone()
        Path(removed).unlink(missing_ok=True)
        _safe("answerCallbackQuery", data={"callback_query_id": cb["id"], "text": "Image removed"})
        _refresh_approval_preview(
            cfg, sid, story, chat_id,
            f"Image #{index + 1} removed from story {sid}. Use Edit images → Add images to add new ones.",
        )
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
    if action in ("addimages", "replaceimages"):
        replace = action == "replaceimages"
        sid = int(cb["data"].split(":")[1])
        with connect() as con:
            row = con.execute("SELECT * FROM stories WHERE id=? AND status='pending'", (sid,)).fetchone()
            if not row:
                _safe("answerCallbackQuery", data={"callback_query_id": cb["id"], "text": "Already handled"})
                return
            count = 0 if replace else len(image_paths(row))
            if count >= MAX_IMAGES:
                _safe("answerCallbackQuery", data={"callback_query_id": cb["id"], "text": "Maximum image count reached"})
                return
            con.execute(
                """INSERT OR REPLACE INTO image_add_requests
                   (user_id, story_id, chat_id, created_at, image_paths, replace) VALUES (?, ?, ?, ?, '[]', ?)""",
                (user_id, sid, str(chat_id), int(time.time()), int(replace)),
            )
            con.execute("DELETE FROM image_edit_requests WHERE user_id=?", (user_id,))
            con.execute("DELETE FROM edit_requests WHERE user_id=?", (user_id,))
            con.execute("DELETE FROM schedule_requests WHERE user_id=?", (user_id,))
        _safe("answerCallbackQuery", data={"callback_query_id": cb["id"], "text": "Send one or more photos"})
        _safe("sendMessage", data={
            "chat_id": chat_id,
            "text": (
                f"Send the new photos (up to {MAX_IMAGES}); they will replace ALL current images. "
                if replace else f"Send one or more photos (up to {MAX_IMAGES - count} more). "
            ) + "You can send them as an album or individually. When finished, send /done. Send /cancel to discard.",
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
