import json
import time
from io import BytesIO

from PIL import Image
from app import pipeline
from app import bot
from app import scheduling
from app.cluster import similarity
from app.config import load_config
from app.db import connect, init_db
from app.post import build_text


def test_similarity():
    assert similarity("Hackers breach Acme Corp database", "Acme Corp database breached by hackers") > 0.4
    assert similarity("Fed holds rates steady", "Drone strike hits port city") < 0.2


def test_category3_always_manual():
    cfg = load_config()
    assert cfg.category_by_id(3).manual_approval is True


def test_admin_chat_ids_support_multiple_and_legacy(monkeypatch):
    monkeypatch.setattr(bot, "env", lambda key: {
        "TELEGRAM_ADMIN_CHAT_IDS": "123, 456,123",
        "TELEGRAM_ADMIN_CHAT_ID": "789",
    }.get(key, ""))
    assert bot.admin_chat_ids() == ["123", "456"]

    monkeypatch.setattr(bot, "env", lambda key: "789" if key == "TELEGRAM_ADMIN_CHAT_ID" else "")
    assert bot.admin_chat_ids() == ["789"]


def test_admin_chat_ids_reject_invalid_values(monkeypatch):
    monkeypatch.setattr(bot, "env", lambda key: "123,not-a-user" if key == "TELEGRAM_ADMIN_CHAT_IDS" else "")
    try:
        bot.admin_chat_ids()
    except ValueError as exc:
        assert "numeric Telegram user IDs" in str(exc)
    else:
        raise AssertionError("Invalid admin IDs should fail")


def test_send_approval_sends_to_every_admin(monkeypatch, tmp_path):
    sent_to = []
    sent_keyboards = []
    image = tmp_path / "preview.png"
    image.write_bytes(b"image")
    monkeypatch.setattr("app.db.DATA_DIR", tmp_path)
    init_db()
    monkeypatch.setattr(bot, "admin_chat_ids", lambda: ["123", "456"])

    def fake_api(method, **kw):
        sent_to.append(kw["data"]["chat_id"])
        sent_keyboards.append(json.loads(kw["data"]["reply_markup"]))
        return {"message_id": len(sent_to)}

    monkeypatch.setattr(bot, "_api", fake_api)
    cfg = load_config()
    story = {
        "id": 7,
        "image_path": str(image),
        "headline": "Headline",
        "hook": "Hook",
        "sources": "[]",
        "unconfirmed": 0,
        "confidence": 0.9,
    }

    assert bot.send_approval(story, cfg.category_by_id(1)) == 1
    assert sent_to == ["123", "456"]
    assert sent_keyboards[0]["inline_keyboard"][0][0]["callback_data"] == "edit:7"
    assert sent_keyboards[0]["inline_keyboard"][0][1]["callback_data"] == "image:7"
    assert sent_keyboards[0]["inline_keyboard"][1][0]["callback_data"] == "ok:7"
    assert sent_keyboards[0]["inline_keyboard"][1][1]["callback_data"] == "schedule:7"
    with connect() as con:
        messages = con.execute(
            "SELECT chat_id, message_id FROM approval_messages WHERE story_id=7 ORDER BY chat_id"
        ).fetchall()
    assert [(row["chat_id"], row["message_id"]) for row in messages] == [("123", 1), ("456", 2)]


def test_approval_action_deletes_previews_from_all_admin_chats(monkeypatch, tmp_path):
    monkeypatch.setattr("app.db.DATA_DIR", tmp_path)
    init_db()
    with connect() as con:
        con.execute("INSERT INTO stories (id, status, approval_msg_id) VALUES (7, 'pending', 101)")
        con.executemany(
            "INSERT INTO approval_messages (story_id, chat_id, message_id) VALUES (7, ?, ?)",
            [("123", 101), ("456", 202)],
        )

    calls = []
    monkeypatch.setattr(bot, "admin_chat_ids", lambda: ["123", "456"])
    monkeypatch.setattr(bot, "_safe", lambda method, **kw: calls.append((method, kw)))
    cfg = load_config()
    bot._handle_callback(cfg, {
        "id": "callback-1",
        "from": {"id": 456},
        "data": "no:7",
        "message": {"chat": {"id": 456}, "message_id": 202},
    })

    deleted = [kw["data"] for method, kw in calls if method == "deleteMessage"]
    assert deleted == [
        {"chat_id": "123", "message_id": 101},
        {"chat_id": "456", "message_id": 202},
    ]
    with connect() as con:
        assert con.execute("SELECT status FROM stories WHERE id=7").fetchone()["status"] == "rejected"


def test_scheduled_reservation_checks_platform_conflicts(monkeypatch, tmp_path):
    monkeypatch.setattr("app.db.DATA_DIR", tmp_path)
    init_db()
    with connect() as con:
        con.executemany(
            "INSERT INTO stories (id, status, headline) VALUES (?, 'pending', ?)",
            [(1, "First story"), (2, "Second story"), (3, "Third story")],
        )
    scheduled_at = 1_900_000_000
    scheduling.reserve_schedule(1, scheduled_at, "Asia/Yerevan", ["telegram"], "123")
    scheduling.reserve_schedule(2, scheduled_at, "Asia/Yerevan", ["facebook"], "456")
    try:
        scheduling.reserve_schedule(3, scheduled_at, "Asia/Yerevan", ["telegram", "facebook"], "123")
    except scheduling.ScheduleError as exc:
        assert "occupied on facebook, telegram" in str(exc)
    else:
        raise AssertionError("Overlapping platform schedules should be rejected")
    with connect() as con:
        assert con.execute("SELECT COUNT(*) c FROM scheduled_posts").fetchone()["c"] == 2
        assert con.execute("SELECT status FROM stories WHERE id=1").fetchone()["status"] == "scheduled"
        assert con.execute("SELECT status FROM stories WHERE id=3").fetchone()["status"] == "pending"


def test_custom_schedule_parses_timezone_and_requires_future():
    timestamp, timezone = scheduling.parse_local_datetime(
        "2030-01-02 18:30 Asia/Yerevan", "UTC"
    )
    assert timestamp > int(time.time())
    assert timezone == "Asia/Yerevan"
    try:
        scheduling.parse_local_datetime("2020-01-02 18:30", "UTC")
    except scheduling.ScheduleError as exc:
        assert "future" in str(exc)
    else:
        raise AssertionError("Past schedule times should be rejected")


def test_due_schedule_publishes_once_and_records_result(monkeypatch, tmp_path):
    monkeypatch.setattr("app.db.DATA_DIR", tmp_path)
    init_db()
    with connect() as con:
        con.execute("INSERT INTO stories (id, category, status) VALUES (9, 1, 'scheduled')")
        con.execute(
            """INSERT INTO scheduled_posts
               (story_id, scheduled_at, timezone, platforms, status, created_by, created_at)
               VALUES (9, 1, 'UTC', '[\"telegram\"]', 'scheduled', '123', 1)"""
        )
    calls = []
    monkeypatch.setattr(
        scheduling, "publish_story",
        lambda cfg, story_id, destinations: calls.append((story_id, destinations)) or {"telegram": "message 10"},
    )

    reports = scheduling.publish_due_posts(load_config())

    assert reports == [(9, {"telegram": "message 10"})]
    assert calls == [(9, ["telegram"])]
    with connect() as con:
        assert con.execute("SELECT status FROM scheduled_posts WHERE story_id=9").fetchone()["status"] == "published"
    assert scheduling.publish_due_posts(load_config()) == []


def test_pending_stories_always_require_explicit_decision(monkeypatch, tmp_path):
    monkeypatch.setattr("app.db.DATA_DIR", tmp_path)
    init_db()
    with connect() as con:
        con.execute(
            "INSERT INTO stories (id, category, status, created) VALUES (10, 1, 'pending', 1)"
        )
    cfg = load_config()
    cfg.category_by_id(1).manual_approval = False
    monkeypatch.setattr(bot, "send_approval", lambda story, cat: 77)
    monkeypatch.setattr(pipeline.publishers, "publish_story", lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError()))

    pipeline.dispatch_pending(cfg)

    with connect() as con:
        story = con.execute("SELECT status, approval_msg_id FROM stories WHERE id=10").fetchone()
    assert story["status"] == "pending"
    assert story["approval_msg_id"] == 77


def test_approve_callback_publishes_immediately(monkeypatch, tmp_path):
    monkeypatch.setattr("app.db.DATA_DIR", tmp_path)
    init_db()
    with connect() as con:
        con.execute("INSERT INTO stories (id, status, approval_msg_id) VALUES (11, 'pending', 88)")
        con.execute(
            "INSERT INTO approval_messages (story_id, chat_id, message_id) VALUES (11, '123', 88)"
        )
    monkeypatch.setattr(bot, "admin_chat_ids", lambda: ["123"])
    monkeypatch.setattr(bot, "_safe", lambda *args, **kwargs: None)
    published = []
    monkeypatch.setattr(bot.publishers, "publish_story",
                        lambda cfg, story_id: published.append(story_id) or {"telegram": "message 12"})

    bot._handle_callback(load_config(), {
        "id": "callback-approve",
        "from": {"id": 123},
        "data": "ok:11",
        "message": {"chat": {"id": 123}, "message_id": 88},
    })

    assert published == [11]
    with connect() as con:
        assert con.execute("SELECT status FROM stories WHERE id=11").fetchone()["status"] == "approved"


def test_admin_can_edit_pending_text_then_get_updated_preview(monkeypatch, tmp_path):
    monkeypatch.setattr("app.db.DATA_DIR", tmp_path)
    init_db()
    with connect() as con:
        con.execute(
            """INSERT INTO stories
               (id, category, status, headline, hook, sources, approval_msg_id)
               VALUES (13, 1, 'pending', 'Original headline', 'Original hook', '[]', 91)"""
        )
        con.execute(
            "INSERT INTO approval_messages (story_id, chat_id, message_id) VALUES (13, '123', 91)"
        )
    monkeypatch.setattr(bot, "admin_chat_ids", lambda: ["123", "456"])
    calls = []
    monkeypatch.setattr(bot, "_safe", lambda method, **kw: calls.append((method, kw)))
    monkeypatch.setattr(bot, "_delete_approval_messages", lambda *args: None)
    previews = []
    monkeypatch.setattr(bot, "send_approval",
                        lambda story, cat: previews.append(story["edited_text"]) or 101)
    monkeypatch.setattr(bot, "notify_admins", lambda text: calls.append(("notification", text)))
    cfg = load_config()
    bot._handle_callback(cfg, {
        "id": "callback-edit",
        "from": {"id": 123},
        "data": "edit:13",
        "message": {"chat": {"id": 123}, "message_id": 91},
    })
    bot._handle_message(cfg, {
        "from": {"id": 123},
        "chat": {"id": 123},
        "text": "Updated headline\n\nUpdated post text",
    })

    with connect() as con:
        story = con.execute("SELECT status, edited_text, approval_msg_id FROM stories WHERE id=13").fetchone()
        request = con.execute("SELECT 1 FROM edit_requests WHERE user_id='123'").fetchone()
    assert story["status"] == "pending"
    assert story["edited_text"] == "Updated headline\n\nUpdated post text"
    assert story["approval_msg_id"] == 101
    assert request is None
    assert previews == ["Updated headline\n\nUpdated post text"]


def test_admin_can_replace_pending_image_and_get_updated_preview(monkeypatch, tmp_path):
    monkeypatch.setattr("app.db.DATA_DIR", tmp_path)
    init_db()
    with connect() as con:
        con.execute(
            """INSERT INTO stories
               (id, category, status, headline, hook, sources, image_path, approval_msg_id)
               VALUES (14, 1, 'pending', 'Headline', 'Hook', '[]', 'old.png', 92)"""
        )
        con.execute(
            "INSERT INTO approval_messages (story_id, chat_id, message_id) VALUES (14, '123', 92)"
        )
    monkeypatch.setattr(bot, "admin_chat_ids", lambda: ["123", "456"])
    calls = []
    monkeypatch.setattr(bot, "_safe", lambda method, **kw: calls.append((method, kw)))
    monkeypatch.setattr(bot, "_download_replacement_image", lambda message, story_id: "new-image.png")
    monkeypatch.setattr(bot, "_delete_approval_messages", lambda *args: None)
    previews = []
    monkeypatch.setattr(bot, "send_approval",
                        lambda story, cat: previews.append(story["image_path"]) or 102)
    monkeypatch.setattr(bot, "notify_admins", lambda text: calls.append(("notification", text)))
    cfg = load_config()
    bot._handle_callback(cfg, {
        "id": "callback-image",
        "from": {"id": 123},
        "data": "image:14",
        "message": {"chat": {"id": 123}, "message_id": 92},
    })
    bot._handle_message(cfg, {
        "from": {"id": 123},
        "chat": {"id": 123},
        "photo": [{"file_id": "test-photo"}],
    })

    with connect() as con:
        story = con.execute("SELECT status, image_path, approval_msg_id FROM stories WHERE id=14").fetchone()
        request = con.execute("SELECT 1 FROM image_edit_requests WHERE user_id='123'").fetchone()
        messages = con.execute("SELECT COUNT(*) c FROM approval_messages WHERE story_id=14").fetchone()
    assert story["status"] == "pending"
    assert story["image_path"] == "new-image.png"
    assert story["approval_msg_id"] == 102
    assert request is None
    assert messages["c"] == 0
    assert previews == ["new-image.png"]


def test_replacement_photo_is_validated_and_saved_as_png(monkeypatch, tmp_path):
    buffer = BytesIO()
    Image.new("RGB", (20, 10), (200, 30, 40)).save(buffer, format="JPEG")

    class FakeResponse:
        content = buffer.getvalue()

        def raise_for_status(self):
            return None

    monkeypatch.setattr("app.db.DATA_DIR", tmp_path / "db")
    monkeypatch.setattr(bot, "IMAGE_DIR", tmp_path / "images")
    monkeypatch.setattr(bot, "_api", lambda method, **kwargs: {"file_path": "photos/photo.jpg"})
    monkeypatch.setattr("app.bot.httpx.get", lambda *args, **kwargs: FakeResponse())

    image_path = bot._download_replacement_image(
        {"photo": [{"file_id": "photo-id"}]}, 15
    )

    assert image_path.endswith("story_15_replacement.png")
    with Image.open(image_path) as saved:
        assert saved.format == "PNG"
        assert saved.size == (20, 10)


def test_replacement_image_requires_photo_upload():
    try:
        bot._download_replacement_image({}, 15)
    except ValueError as exc:
        assert "as a photo" in str(exc)
    else:
        raise AssertionError("Missing photo should be rejected")


def test_schedule_slot_callback_records_explicit_schedule(monkeypatch, tmp_path):
    monkeypatch.setattr("app.db.DATA_DIR", tmp_path)
    init_db()
    with connect() as con:
        con.execute(
            "INSERT INTO stories (id, status, headline, approval_msg_id) VALUES (12, 'pending', 'Scheduled story', 90)"
        )
        con.execute(
            "INSERT INTO approval_messages (story_id, chat_id, message_id) VALUES (12, '123', 90)"
        )
    monkeypatch.setattr(bot, "admin_chat_ids", lambda: ["123"])
    calls = []
    monkeypatch.setattr(bot, "_safe", lambda method, **kw: calls.append((method, kw)))
    cfg = load_config()
    bot._handle_callback(cfg, {
        "id": "callback-slot",
        "from": {"id": 123},
        "data": "slot:12:2030-01-02:1800",
        "message": {"chat": {"id": 123}, "message_id": 90},
    })

    with connect() as con:
        story = con.execute("SELECT status FROM stories WHERE id=12").fetchone()
        scheduled = con.execute(
            "SELECT scheduled_at, timezone, platforms, status FROM scheduled_posts WHERE story_id=12"
        ).fetchone()
    assert story["status"] == "scheduled"
    assert scheduled["timezone"] == "Asia/Yerevan"
    assert json.loads(scheduled["platforms"]) == cfg.publish_to
    assert scheduled["status"] == "scheduled"
    assert any(method == "deleteMessage" for method, _ in calls)
    assert any(method == "answerCallbackQuery" and kw["data"]["text"] == "Scheduled"
               for method, kw in calls)


def test_slot_menu_encodes_callback_time_without_colon(monkeypatch):
    calls = []
    monkeypatch.setattr(bot, "_safe", lambda method, **kw: calls.append((method, kw)))
    monkeypatch.setattr(bot, "slot_conflicts", lambda scheduled_at, platforms: [])

    bot._send_slot_menu(load_config(), 7, "2030-01-02", 123)

    payload = next(kw["data"] for method, kw in calls if method == "sendMessage")
    keyboard = json.loads(payload["reply_markup"])["inline_keyboard"]
    callbacks = [button["callback_data"] for row in keyboard for button in row]
    assert "slot:7:2030-01-02:0900" in callbacks


def test_build_text_disclaimer_and_x_limit(monkeypatch, tmp_path):
    cfg = load_config()
    story = {"headline": "H" * 100, "hook": "W" * 300, "sources": json.dumps(["https://a.com/x", "https://b.com/y"])}
    txt = build_text(story, cfg.category_by_id(2), "x")
    assert len(txt) <= 280 and txt.endswith("https://a.com/x")
    assert "Not financial advice." in build_text({**story, "hook": "short"}, cfg.category_by_id(2))
    edited = build_text(
        {**story, "edited_text": "Editor headline\n\nEditor body"},
        cfg.category_by_id(2),
        "facebook",
    )
    assert edited.startswith("Editor headline\n\nEditor body\n\nNot financial advice.")


class FakeLLM:
    def json(self, prompt):
        return {"relevant": True, "category": 1}


def test_classify_clusters_similar_items(monkeypatch, tmp_path):
    monkeypatch.setattr("app.db.DATA_DIR", tmp_path)
    init_db()
    cfg = load_config()
    with connect() as con:
        for i, (src, title) in enumerate([("a", "Hackers breach Acme Corp customer database"),
                                           ("b", "Acme Corp customer database breached by hackers")]):
            con.execute("INSERT INTO items(url_hash,source,domain,url,title,text,published,fetched) VALUES(?,?,?,?,?,?,1,1)",
                        (str(i), src, f"{src}.com", f"https://{src}.com/1", title, ""))
    pipeline.classify_new(cfg, FakeLLM())
    with connect() as con:
        assert con.execute("SELECT COUNT(*) c FROM stories").fetchone()["c"] == 1
