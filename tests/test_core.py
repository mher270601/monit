import json
import sqlite3
import time
from io import BytesIO

from PIL import Image, ImageChops, ImageDraw
from app import main as app_main
from app import pipeline
from app import bot
from app import scheduling
from app.cluster import similarity
from app.config import load_config
from app.db import connect, init_db
from app.images import (
    _draw_abstract_background,
    _fit_text_layout,
    compose_editorial_card,
    image_paths,
    _printable_text,
    market_asset,
    story_topic,
)
from app.llm import DailyQuotaExceeded, LLM
from app.post import build_text
from app.publishers import platforms
from app.visual_sources import search_commons
from app.visuals import create_story_graphic, select_visual


def test_similarity():
    assert similarity("Hackers breach Acme Corp database", "Acme Corp database breached by hackers") > 0.4
    assert similarity("Fed holds rates steady", "Drone strike hits port city") < 0.2


def test_category3_always_manual():
    cfg = load_config()
    assert cfg.category_by_id(3).manual_approval is True


def test_main_exits_cleanly_on_keyboard_interrupt(monkeypatch, caplog):
    def interrupt():
        raise KeyboardInterrupt

    monkeypatch.setattr(app_main.sys, "argv", ["app.main"])
    monkeypatch.setattr(app_main, "run", interrupt)

    with caplog.at_level("INFO", logger="monit"):
        app_main.main()

    assert "Interrupted; shutting down." in caplog.text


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


def test_llm_request_budget_counts_fallback_http_attempts(monkeypatch, tmp_path):
    monkeypatch.setattr("app.db.DATA_DIR", tmp_path)
    init_db()
    requests = []

    class UnavailableResponse:
        status_code = 503
        text = "temporarily unavailable"

    monkeypatch.setattr(
        "app.llm.httpx.post",
        lambda url, **kwargs: requests.append(url) or UnavailableResponse(),
    )
    monkeypatch.setattr("app.llm.time.sleep", lambda seconds: None)
    llm = LLM("primary-model", max_requests_per_day=2)

    try:
        llm.json("test prompt", retries=1)
    except DailyQuotaExceeded:
        pass
    else:
        raise AssertionError("The daily Gemini request budget should stop fallback attempts")

    with connect() as con:
        used = con.execute("SELECT SUM(attempts) AS attempts FROM llm_request_usage").fetchone()["attempts"]
    assert len(requests) == 2
    assert used == 2


def test_gemini_image_generation_uses_shared_daily_budget(monkeypatch, tmp_path):
    monkeypatch.setattr("app.db.DATA_DIR", tmp_path)
    init_db()
    requests = []

    class ImageResponse:
        status_code = 200

        def raise_for_status(self):
            return None

        def json(self):
            return {"steps": [{
                "type": "model_output",
                "content": [{"type": "image", "data": "aGVsbG8="}],
            }]}

    def fake_post(url, **kwargs):
        requests.append((url, kwargs))
        return ImageResponse()

    monkeypatch.setattr("app.llm.httpx.post", fake_post)
    monkeypatch.setattr("app.llm.env", lambda name: "test-key")
    image = LLM("analysis-model", max_requests_per_day=1).generate_image(
        "abstract illustration", "gemini-image-model"
    )

    assert image == b"hello"
    assert len(requests) == 1
    url, request = requests[0]
    assert url.endswith("/v1beta/interactions")
    assert request["json"]["model"] == "gemini-image-model"
    assert request["json"]["response_format"]["aspect_ratio"] == "1:1"
    assert request["headers"]["x-goog-api-key"] == "test-key"
    assert request["headers"]["Api-Revision"]
    with connect() as con:
        used = con.execute("SELECT SUM(attempts) AS attempts FROM llm_request_usage").fetchone()["attempts"]
    assert used == 1


def test_commons_search_rejects_unlicensed_and_uncredited_results(monkeypatch):
    class CommonsResponse:
        def raise_for_status(self):
            return None

        def json(self):
            def page(title, license_name, artist):
                metadata = {
                    "LicenseShortName": {"value": license_name},
                    "LicenseUrl": {"value": "https://creativecommons.org/licenses/by/4.0/"},
                    "Artist": {"value": artist},
                }
                return {
                    "title": title,
                    "imageinfo": [{
                        "extmetadata": metadata,
                        "descriptionurl": f"https://commons.wikimedia.org/wiki/{title.replace(' ', '_')}",
                        "thumburl": f"https://upload.wikimedia.org/{title}.jpg",
                    }],
                }
            return {"query": {"pages": [
                page("File:Reusable.jpg", "CC BY 4.0", "Example Author"),
                page("File:NoCredit.jpg", "CC BY 4.0", ""),
                page("File:Restricted.jpg", "All rights reserved", "Example Author"),
            ]}}

    monkeypatch.setattr("app.visual_sources.httpx.get", lambda *args, **kwargs: CommonsResponse())

    candidates = search_commons("test story")

    assert len(candidates) == 1
    assert candidates[0]["attribution"] == "Example Author"
    assert candidates[0]["license_name"] == "CC BY 4.0"


def test_editorial_card_is_square_and_branded(monkeypatch, tmp_path):
    monkeypatch.setattr("app.images.IMAGE_DIR", tmp_path)

    path = compose_editorial_card(1, 1, "A story-specific headline", subtitle="Why it matters")

    with Image.open(path) as image:
        assert image.size == (1080, 1080)
        assert image.format == "PNG"


def test_crypto_stories_get_distinct_asset_specific_art(monkeypatch, tmp_path):
    monkeypatch.setattr("app.images.IMAGE_DIR", tmp_path)
    bitcoin_path = compose_editorial_card(1, 2, "Bitcoin ETF sees new inflows")
    ethereum_path = compose_editorial_card(2, 2, "Ethereum developers announce an upgrade")

    assert market_asset("Bitcoin ETF sees new inflows") == "bitcoin"
    assert market_asset("Ethereum developers announce an upgrade") == "ethereum"
    with Image.open(bitcoin_path) as bitcoin, Image.open(ethereum_path) as ethereum:
        bitcoin_art = bitcoin.crop((400, 230, 1080, 640))
        ethereum_art = ethereum.crop((400, 230, 1080, 640))
        assert ImageChops.difference(bitcoin_art, ethereum_art).getbbox() is not None


def test_background_art_stops_before_headline_area():
    image = Image.new("RGB", (1080, 1080))
    _draw_abstract_background(image, 1, (79, 156, 207), "Ransomware breach")

    for y in (635, 644):
        row = [image.getpixel((x, y)) for x in (0, 200, 540, 900, 1079)]
        assert len(set(row)) == 1


def test_story_topics_select_specific_motifs():
    assert story_topic("WhatsApp adds post-quantum encryption") == "messaging"
    assert story_topic("Nvidia unveils new AI chip") == "ai"
    assert story_topic("EU parliament votes on sanctions") == "government"
    assert story_topic("Quiet day in local news") is None


def test_card_text_drops_emoji_that_render_as_boxes():
    assert _printable_text("🔐🛡️ WhatsApp Rolls Out Encryption") == "WhatsApp Rolls Out Encryption"


def test_editorial_card_does_not_draw_rectangular_shapes(monkeypatch, tmp_path):
    def reject_rectangle(*args, **kwargs):
        raise AssertionError("Editorial cards should use the line-and-curve art direction")

    monkeypatch.setattr("app.images.IMAGE_DIR", tmp_path)
    monkeypatch.setattr(ImageDraw.ImageDraw, "rectangle", reject_rectangle)
    monkeypatch.setattr(ImageDraw.ImageDraw, "rounded_rectangle", reject_rectangle)

    compose_editorial_card(1, 1, "Ransomware breach exposed data")


def test_editorial_headline_and_subtitle_fit_separate_safe_areas():
    draw = ImageDraw.Draw(Image.new("RGB", (1080, 1080)))
    layouts = [
        _fit_text_layout(
            draw,
            "A deliberately very long headline that needs to be wrapped and reduced to fit safely",
            "A subtitle with enough detail to wrap without colliding with the headline or footer.",
        ),
        _fit_text_layout(draw, "X" * 500, "Long unbroken subject"),
    ]
    for font, lines, line_height, title_top, subtitle_font, subtitle_lines, subtitle_top in layouts:
        title_bottom = title_top + len(lines) * line_height
        subtitle_bounds = draw.textbbox((0, 0), "Ag", font=subtitle_font)
        subtitle_bottom = subtitle_top + (len(subtitle_lines) - 1) * 34 + subtitle_bounds[3]

        assert len(lines) <= 3
        assert len(subtitle_lines) <= 2
        assert title_bottom <= subtitle_top
        assert subtitle_bottom <= 965
        assert all(draw.textbbox((0, 0), line, font=font)[2] <= 960 for line in lines)


def test_visual_assets_schema_migrates_existing_rows(monkeypatch, tmp_path):
    database_dir = tmp_path / "db"
    database_dir.mkdir()
    legacy = database_dir / "monit.db"
    with sqlite3.connect(legacy) as con:
        con.execute(
            """CREATE TABLE visual_assets (
                id INTEGER PRIMARY KEY, story_id INTEGER NOT NULL, path TEXT NOT NULL,
                visual_type TEXT NOT NULL, provider TEXT NOT NULL, source_title TEXT,
                source_url TEXT, source_file_url TEXT, license_name TEXT, license_url TEXT,
                attribution TEXT, retrieved_at INTEGER NOT NULL, style TEXT, model TEXT,
                prompt TEXT, modifications TEXT NOT NULL, license_status TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'candidate', created_by TEXT, selected_at INTEGER
            )"""
        )
    monkeypatch.setattr("app.db.DATA_DIR", database_dir)

    init_db()

    with connect() as con:
        columns = {row["name"] for row in con.execute("PRAGMA table_info(visual_assets)")}
    assert {"raw_path", "source_date"}.issubset(columns)


def test_selecting_visual_updates_story_and_provenance(monkeypatch, tmp_path):
    monkeypatch.setattr("app.db.DATA_DIR", tmp_path / "db")
    monkeypatch.setattr("app.images.IMAGE_DIR", tmp_path / "images")
    init_db()
    raw_path = tmp_path / "source.png"
    Image.new("RGB", (240, 160), (25, 55, 85)).save(raw_path)
    with connect() as con:
        con.execute(
            """INSERT INTO stories
               (id, category, title, created, status, headline, hook, image_path, sources)
               VALUES (31, 3, 'Story title', ?, 'pending', 'Story headline', 'Story hook', 'old.png', '[]')""",
            (time.time(),),
        )
        con.execute(
            """INSERT INTO visual_assets
               (id, story_id, path, visual_type, provider, source_title, source_url,
                license_name, license_url, attribution, retrieved_at, modifications,
                license_status, status, raw_path)
               VALUES (41, 31, 'candidate.png', 'licensed_image_candidate', 'Wikimedia Commons',
                'File:Example.jpg', 'https://commons.wikimedia.org/wiki/File:Example.jpg',
                'CC BY 4.0', 'https://creativecommons.org/licenses/by/4.0/',
                'Example Author', ?, 'Cropped to square', 'verified_reuse_license',
                'candidate', ?)""",
            (int(time.time()), str(raw_path)),
        )

    assert select_visual(31, 41, "123") is False
    assert select_visual(31, 41, "123", "authentic_photo") is True

    with connect() as con:
        story = con.execute(
            "SELECT image_path, visual_asset_id, visual_type, visual_credit, visual_license FROM stories WHERE id=31"
        ).fetchone()
        asset = con.execute(
            "SELECT status, path, selected_at, modifications, visual_type FROM visual_assets WHERE id=41"
        ).fetchone()
    assert story["visual_asset_id"] == 41
    assert story["visual_type"] == "authentic_photo"
    assert story["visual_credit"] == "Example Author"
    assert story["visual_license"] == "CC BY 4.0"
    assert story["image_path"] == asset["path"]
    assert asset["status"] == "selected"
    assert asset["selected_at"] is not None
    assert "approved by an editor" in asset["modifications"]
    assert asset["status"] == "selected"
    assert asset["visual_type"] == "authentic_photo"
    with Image.open(story["image_path"]) as image:
        assert image.size == (1080, 1080)


def test_story_specific_graphic_can_be_previewed_and_selected(monkeypatch, tmp_path):
    monkeypatch.setattr("app.db.DATA_DIR", tmp_path / "db")
    monkeypatch.setattr("app.images.IMAGE_DIR", tmp_path / "images")
    init_db()
    with connect() as con:
        con.execute(
            """INSERT INTO stories
               (id, category, title, created, status, headline, hook, image_path, sources)
               VALUES (32, 2, 'Bitcoin article', ?, 'pending', 'Bitcoin rallies after ETF news',
                'Institutional investors added exposure.', 'old.png', '[]')""",
            (time.time(),),
        )
    story = {
        "id": 32, "category": 2, "title": "Bitcoin article",
        "headline": "Bitcoin rallies after ETF news",
        "hook": "Institutional investors added exposure.",
    }

    candidate = create_story_graphic(story, "123")

    assert candidate["visual_type"] == "editorial_illustration"
    assert candidate["provider"] == "OSTRACE"
    assert candidate["status"] == "candidate"
    assert select_visual(32, candidate["id"], "123", "editorial_illustration")
    with connect() as con:
        selected = con.execute(
            "SELECT visual_type, visual_credit FROM stories WHERE id=32"
        ).fetchone()
    assert selected["visual_type"] == "editorial_illustration"
    assert selected["visual_credit"] == "OSTRACE"


def test_visual_generation_429_is_reported_without_sending_missing_assets(monkeypatch, tmp_path, caplog):
    monkeypatch.setattr("app.db.DATA_DIR", tmp_path)
    init_db()
    with connect() as con:
        con.execute(
            """INSERT INTO stories
               (id, category, title, created, status, headline, hook, sources)
               VALUES (33, 2, 'Crypto story', ?, 'pending', 'Bitcoin update', 'Short hook', '[]')""",
            (time.time(),),
        )
    request = bot.httpx.Request("POST", "https://generativelanguage.googleapis.com/v1beta/interactions")
    response = bot.httpx.Response(429, request=request)
    rate_limit = bot.httpx.HTTPStatusError("rate limited", request=request, response=response)

    def raise_rate_limit(*args, **kwargs):
        raise rate_limit

    def unexpected_send(*args, **kwargs):
        raise AssertionError("No candidates should be sent")

    sent = []
    monkeypatch.setattr(bot, "admin_chat_ids", lambda: ["123"])
    monkeypatch.setattr(bot, "generate_illustration", raise_rate_limit)
    monkeypatch.setattr(bot, "_safe", lambda method, **kwargs: sent.append((method, kwargs)))
    monkeypatch.setattr(bot, "_send_visual_candidates", unexpected_send)

    bot._handle_callback(load_config(), {
        "id": "visual-rate-limit",
        "from": {"id": 123},
        "data": "visgen:33:abstract",
        "message": {"chat": {"id": 123}, "message_id": 1},
    })

    messages = [kwargs["data"]["text"] for method, kwargs in sent if method == "sendMessage"]
    assert any("rate-limiting" in message and "unchanged" in message for message in messages)
    assert "callback failed" not in caplog.text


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
    assert sent_keyboards[0]["inline_keyboard"][0][1]["callback_data"] == "images:7"
    assert sent_keyboards[0]["inline_keyboard"][0][2]["callback_data"] == "visuals:7"
    assert sent_keyboards[0]["inline_keyboard"][1][0]["callback_data"] == "ok:7"
    assert sent_keyboards[0]["inline_keyboard"][1][1]["callback_data"] == "schedule:7"
    with connect() as con:
        messages = con.execute(
            "SELECT chat_id, message_id FROM approval_messages WHERE story_id=7 ORDER BY chat_id"
        ).fetchall()
    assert [(row["chat_id"], row["message_id"]) for row in messages] == [("123", 1), ("456", 2)]


def test_licensed_image_candidates_require_editorial_type_choice():
    keyboard = bot._visual_candidate_actions({
        "id": 41,
        "story_id": 31,
        "visual_type": "licensed_image_candidate",
        "provider": "Wikimedia Commons",
    }, 8)
    callbacks = [
        button["callback_data"]
        for row in keyboard["inline_keyboard"]
        for button in row
    ]

    assert "visuse:31:41:authentic_photo" in callbacks
    assert "visuse:31:41:archival_image" in callbacks
    assert "vismore:31:8" in callbacks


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
               (id, category, status, headline, hook, sources, image_path, approval_msg_id,
                visual_asset_id, visual_type, visual_credit, visual_source_url, visual_license, visual_license_url)
               VALUES (14, 1, 'pending', 'Headline', 'Hook', '[]', 'old.png', 92,
                51, 'authentic_photo', 'Photographer', 'https://commons.wikimedia.org/wiki/File:Old.jpg',
                'CC BY 4.0', 'https://creativecommons.org/licenses/by/4.0/')"""
        )
        con.execute(
            """INSERT INTO visual_assets
               (id, story_id, path, visual_type, provider, retrieved_at, modifications,
                license_status, status)
               VALUES (51, 14, 'old.png', 'authentic_photo', 'Wikimedia Commons', ?, 'cropped',
                'verified_reuse_license', 'selected')""",
            (int(time.time()),),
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
        story = con.execute(
            "SELECT status, image_path, approval_msg_id, visual_type, visual_credit, visual_asset_id FROM stories WHERE id=14"
        ).fetchone()
        request = con.execute("SELECT 1 FROM image_edit_requests WHERE user_id='123'").fetchone()
        messages = con.execute("SELECT COUNT(*) c FROM approval_messages WHERE story_id=14").fetchone()
        visual_status = con.execute("SELECT status FROM visual_assets WHERE id=51").fetchone()["status"]
    assert story["status"] == "pending"
    assert story["image_path"] == "new-image.png"
    assert story["approval_msg_id"] == 102
    assert story["visual_type"] == "admin_upload"
    assert story["visual_credit"] is None
    assert story["visual_asset_id"] is None
    assert visual_status == "superseded"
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
    monkeypatch.setattr("app.images.IMAGE_DIR", tmp_path / "images")
    monkeypatch.setattr(bot, "_api", lambda method, **kwargs: {"file_path": "photos/photo.jpg"})
    monkeypatch.setattr("app.bot.httpx.get", lambda *args, **kwargs: FakeResponse())

    image_path = bot._download_replacement_image(
        {"photo": [{"file_id": "photo-id"}]}, 15
    )

    assert image_path.endswith(".png")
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


def test_image_paths_preserves_legacy_and_appends_unique_paths():
    assert image_paths({"image_path": "one.png"}) == ["one.png"]
    assert image_paths({
        "image_path": "one.png",
        "image_paths": json.dumps(["two.png", "one.png", "three.png"]),
    }) == ["one.png", "two.png", "three.png"]


def test_approval_preview_sends_album_and_persists_all_message_ids(monkeypatch, tmp_path):
    images = []
    for name in ("one.png", "two.png"):
        path = tmp_path / name
        path.write_bytes(b"image")
        images.append(str(path))
    monkeypatch.setattr("app.db.DATA_DIR", tmp_path / "db")
    init_db()
    monkeypatch.setattr(bot, "admin_chat_ids", lambda: ["123"])
    calls = []

    def fake_api(method, **kwargs):
        calls.append((method, kwargs))
        if method == "sendMediaGroup":
            return [{"message_id": 41}, {"message_id": 42}]
        return {"message_id": 43}

    monkeypatch.setattr(bot, "_api", fake_api)
    story = {
        "id": 16,
        "image_path": images[0],
        "image_paths": json.dumps([images[1]]),
        "headline": "Headline",
        "hook": "Hook",
        "sources": "[]",
        "unconfirmed": 0,
        "confidence": 0.9,
    }

    assert bot.send_approval(story, load_config().category_by_id(1)) == 43
    assert [method for method, _ in calls] == ["sendMediaGroup", "sendMessage"]
    media = json.loads(calls[0][1]["data"]["media"])
    assert len(media) == 2
    with connect() as con:
        row = con.execute(
            "SELECT message_id, message_ids FROM approval_messages WHERE story_id=16"
        ).fetchone()
    assert row["message_id"] == 43
    assert json.loads(row["message_ids"]) == [41, 42, 43]


def test_delete_album_preview_removes_all_preview_messages(monkeypatch, tmp_path):
    monkeypatch.setattr("app.db.DATA_DIR", tmp_path)
    init_db()
    with connect() as con:
        con.execute(
            """INSERT INTO approval_messages (story_id, chat_id, message_id, message_ids)
               VALUES (17, '123', 53, '[51, 52, 53]')"""
        )
    calls = []
    monkeypatch.setattr(bot, "_safe", lambda method, **kwargs: calls.append((method, kwargs)))

    bot._delete_approval_messages(17, {"chat": {"id": 123}}, None)

    assert calls == [("deleteMessages", {
        "data": {"chat_id": "123", "message_ids": "[51, 52, 53]"}
    })]


def test_add_images_commits_staged_images_on_done(monkeypatch, tmp_path):
    monkeypatch.setattr("app.db.DATA_DIR", tmp_path)
    init_db()
    with connect() as con:
        con.execute(
            """INSERT INTO stories
               (id, category, status, headline, hook, sources, image_path, approval_msg_id)
               VALUES (18, 1, 'pending', 'Headline', 'Hook', '[]', 'first.png', 61)"""
        )
        con.execute(
            """INSERT INTO image_add_requests (user_id, story_id, chat_id, created_at, image_paths)
               VALUES ('123', 18, '123', 1, '["second.png", "third.png"]')"""
        )
        con.execute(
            "INSERT INTO approval_messages (story_id, chat_id, message_id) VALUES (18, '123', 61)"
        )
    monkeypatch.setattr(bot, "admin_chat_ids", lambda: ["123"])
    monkeypatch.setattr(bot, "_safe", lambda *args, **kwargs: None)
    monkeypatch.setattr(bot, "_delete_approval_messages", lambda *args: None)
    monkeypatch.setattr(bot, "send_approval", lambda story, cat: 62)
    monkeypatch.setattr(bot, "notify_admins", lambda text: None)

    bot._handle_message(load_config(), {
        "from": {"id": 123},
        "chat": {"id": 123},
        "text": "/done",
    })

    with connect() as con:
        story = con.execute("SELECT image_path, image_paths, status FROM stories WHERE id=18").fetchone()
        request = con.execute("SELECT 1 FROM image_add_requests WHERE user_id='123'").fetchone()
    assert story["status"] == "pending"
    assert image_paths(story) == ["first.png", "second.png", "third.png"]
    assert request is None


def test_replace_images_swaps_all_images_on_done(monkeypatch, tmp_path):
    monkeypatch.setattr("app.db.DATA_DIR", tmp_path)
    init_db()
    with connect() as con:
        con.execute(
            """INSERT INTO stories
               (id, category, status, headline, hook, sources, image_path, image_paths, approval_msg_id)
               VALUES (20, 1, 'pending', 'Headline', 'Hook', '[]', 'old1.png', '["old2.png"]', 64)"""
        )
        con.execute(
            """INSERT INTO image_add_requests (user_id, story_id, chat_id, created_at, image_paths, replace)
               VALUES ('123', 20, '123', 1, '["new1.png", "new2.png"]', 1)"""
        )
    monkeypatch.setattr(bot, "admin_chat_ids", lambda: ["123"])
    monkeypatch.setattr(bot, "_safe", lambda *args, **kwargs: None)
    monkeypatch.setattr(bot, "_delete_approval_messages", lambda *args: None)
    monkeypatch.setattr(bot, "send_approval", lambda story, cat: 65)
    monkeypatch.setattr(bot, "notify_admins", lambda text: None)

    bot._handle_message(load_config(), {"from": {"id": 123}, "chat": {"id": 123}, "text": "/done"})

    with connect() as con:
        story = con.execute("SELECT image_path, image_paths FROM stories WHERE id=20").fetchone()
    assert image_paths(story) == ["new1.png", "new2.png"]


def test_remove_image_keeps_the_others(monkeypatch, tmp_path):
    monkeypatch.setattr("app.db.DATA_DIR", tmp_path)
    init_db()
    with connect() as con:
        con.execute(
            """INSERT INTO stories
               (id, category, status, headline, hook, sources, image_path, image_paths, approval_msg_id)
               VALUES (21, 1, 'pending', 'Headline', 'Hook', '[]', 'a.png', '["b.png"]', 66)"""
        )
    monkeypatch.setattr(bot, "_safe", lambda *args, **kwargs: None)
    monkeypatch.setattr(bot, "admin_chat_ids", lambda: ["123"])
    refreshed = []
    monkeypatch.setattr(bot, "_refresh_approval_preview", lambda *args: refreshed.append(args))
    bot._handle_callback(load_config(), {
        "id": "cb", "data": "rmimg:21:0", "from": {"id": 123},
        "message": {"chat": {"id": 123}, "message_id": 1},
    })
    with connect() as con:
        story = con.execute("SELECT image_path, image_paths FROM stories WHERE id=21").fetchone()
    assert image_paths(story) == ["b.png"]
    assert refreshed


def test_edit_images_menu_shows_add_replace_and_remove_options(monkeypatch, tmp_path):
    monkeypatch.setattr("app.db.DATA_DIR", tmp_path)
    init_db()
    with connect() as con:
        con.execute(
            """INSERT INTO stories
               (id, category, status, headline, hook, sources, image_path, image_paths)
               VALUES (22, 1, 'pending', 'Headline', 'Hook', '[]', 'a.png', '["b.png"]')"""
        )
    calls = []
    monkeypatch.setattr(bot, "_safe", lambda method, **kw: calls.append((method, kw)))
    monkeypatch.setattr(bot, "admin_chat_ids", lambda: ["123"])

    bot._handle_callback(load_config(), {
        "id": "cb", "data": "images:22", "from": {"id": 123},
        "message": {"chat": {"id": 123}, "message_id": 1},
    })

    keyboard = json.loads(calls[-1][1]["data"]["reply_markup"])["inline_keyboard"]
    assert [button["callback_data"].split(":")[0] for row in keyboard for button in row] == [
        "addimages", "replaceimages", "selectreplace", "selectremove",
    ]


def test_selected_images_can_be_replaced_without_changing_album_order(monkeypatch, tmp_path):
    monkeypatch.setattr("app.db.DATA_DIR", tmp_path)
    init_db()
    with connect() as con:
        con.execute(
            """INSERT INTO stories
               (id, category, status, headline, hook, sources, image_path, image_paths)
               VALUES (23, 1, 'pending', 'Headline', 'Hook', '[]', 'old1.png', '["keep.png", "old3.png"]')"""
        )
    monkeypatch.setattr(bot, "admin_chat_ids", lambda: ["123"])
    monkeypatch.setattr(bot, "_safe", lambda *args, **kwargs: None)
    replacement_paths = iter(["new1.png", "new3.png"])
    monkeypatch.setattr(bot, "_download_replacement_image", lambda message, story_id: next(replacement_paths))
    refreshed = []
    monkeypatch.setattr(bot, "_refresh_approval_preview", lambda *args: refreshed.append(args))
    callback_base = {
        "from": {"id": 123},
        "message": {"chat": {"id": 123}, "message_id": 1},
    }

    for callback_data in ("selectreplace:23", "imgsel:23:replace:0", "imgsel:23:replace:2", "imgapply:23"):
        bot._handle_callback(load_config(), dict(callback_base, id="cb", data=callback_data))

    with connect() as con:
        request = con.execute(
            "SELECT target_indices FROM image_add_requests WHERE user_id='123'"
        ).fetchone()
    assert json.loads(request["target_indices"]) == [0, 2]

    for _ in range(2):
        bot._handle_message(load_config(), {
            "from": {"id": 123}, "chat": {"id": 123}, "photo": [{"file_id": "photo"}],
        })
    bot._handle_message(load_config(), {
        "from": {"id": 123}, "chat": {"id": 123}, "text": "/done",
    })

    with connect() as con:
        story = con.execute("SELECT image_path, image_paths FROM stories WHERE id=23").fetchone()
    assert image_paths(story) == ["new1.png", "keep.png", "new3.png"]
    assert refreshed


def test_selected_images_can_be_removed_together(monkeypatch, tmp_path):
    monkeypatch.setattr("app.db.DATA_DIR", tmp_path)
    init_db()
    with connect() as con:
        con.execute(
            """INSERT INTO stories
               (id, category, status, headline, hook, sources, image_path, image_paths)
               VALUES (24, 1, 'pending', 'Headline', 'Hook', '[]', 'a.png', '["b.png", "c.png", "d.png"]')"""
        )
    monkeypatch.setattr(bot, "admin_chat_ids", lambda: ["123"])
    monkeypatch.setattr(bot, "_safe", lambda *args, **kwargs: None)
    refreshed = []
    monkeypatch.setattr(bot, "_refresh_approval_preview", lambda *args: refreshed.append(args))
    callback_base = {
        "from": {"id": 123},
        "message": {"chat": {"id": 123}, "message_id": 1},
    }

    for callback_data in ("selectremove:24", "imgsel:24:remove:0", "imgsel:24:remove:2", "imgapply:24"):
        bot._handle_callback(load_config(), dict(callback_base, id="cb", data=callback_data))

    with connect() as con:
        story = con.execute("SELECT image_path, image_paths FROM stories WHERE id=24").fetchone()
    assert image_paths(story) == ["b.png", "d.png"]
    assert refreshed


def test_selected_remove_requires_at_least_one_image_to_remain(monkeypatch, tmp_path):
    monkeypatch.setattr("app.db.DATA_DIR", tmp_path)
    init_db()
    with connect() as con:
        con.execute(
            """INSERT INTO stories
               (id, category, status, headline, hook, sources, image_path, image_paths)
               VALUES (25, 1, 'pending', 'Headline', 'Hook', '[]', 'a.png', '["b.png"]')"""
        )
    calls = []
    monkeypatch.setattr(bot, "admin_chat_ids", lambda: ["123"])
    monkeypatch.setattr(bot, "_safe", lambda method, **kw: calls.append((method, kw)))
    callback_base = {
        "from": {"id": 123},
        "message": {"chat": {"id": 123}, "message_id": 1},
    }

    for callback_data in ("selectremove:25", "imgsel:25:remove:0", "imgsel:25:remove:1", "imgapply:25"):
        bot._handle_callback(load_config(), dict(callback_base, id="cb", data=callback_data))

    with connect() as con:
        story = con.execute("SELECT image_path, image_paths FROM stories WHERE id=25").fetchone()
    assert image_paths(story) == ["a.png", "b.png"]
    assert any(
        method == "answerCallbackQuery" and kw["data"]["text"] == "Keep at least one image"
        for method, kw in calls
    )


def test_add_images_collects_uploaded_photos_until_done(monkeypatch, tmp_path):
    monkeypatch.setattr("app.db.DATA_DIR", tmp_path)
    init_db()
    with connect() as con:
        con.execute(
            """INSERT INTO stories
               (id, category, status, headline, hook, sources, image_path, approval_msg_id)
               VALUES (19, 1, 'pending', 'Headline', 'Hook', '[]', 'first.png', 63)"""
        )
        con.execute(
            """INSERT INTO image_add_requests (user_id, story_id, chat_id, created_at)
               VALUES ('123', 19, '123', 1)"""
        )
    monkeypatch.setattr(bot, "admin_chat_ids", lambda: ["123"])
    monkeypatch.setattr(bot, "_download_replacement_image", lambda message, story_id: "second.png")
    monkeypatch.setattr(bot, "_safe", lambda *args, **kwargs: None)

    bot._handle_message(load_config(), {
        "from": {"id": 123},
        "chat": {"id": 123},
        "photo": [{"file_id": "photo-id"}],
    })

    with connect() as con:
        request = con.execute(
            "SELECT image_paths FROM image_add_requests WHERE user_id='123'"
        ).fetchone()
    assert json.loads(request["image_paths"]) == ["second.png"]


def test_add_images_rejects_more_than_platform_common_limit():
    try:
        image_paths({
            "image_path": "one.png",
            "image_paths": json.dumps([f"{index}.png" for index in range(10)]),
        })
    except ValueError as exc:
        assert "at most 10 images" in str(exc)
    else:
        raise AssertionError("More than 10 images should be rejected")


def test_telegram_publisher_sends_multiple_images_as_album(monkeypatch, tmp_path):
    paths = []
    for name in ("first.png", "second.png"):
        path = tmp_path / name
        path.write_bytes(b"image")
        paths.append(str(path))
    calls = []

    class Response:
        def raise_for_status(self):
            return None

        def json(self):
            return {"result": [{"message_id": 71}, {"message_id": 72}]}

    monkeypatch.setattr(platforms, "env", lambda key: {
        "TELEGRAM_BOT_TOKEN": "bot-token",
        "TELEGRAM_CHANNEL": "@channel",
    }.get(key, ""))
    monkeypatch.setattr(platforms.httpx, "post", lambda *args, **kwargs: calls.append((args, kwargs)) or Response())
    story = {
        "image_path": paths[0],
        "image_paths": json.dumps(paths[1:]),
        "headline": "Headline",
        "hook": "Hook",
        "sources": "[]",
    }

    result = platforms.telegram(story, load_config().category_by_id(1))

    assert result == "messages 71, 72"
    assert calls[0][0][0].endswith("/sendMediaGroup")
    media = json.loads(calls[0][1]["data"]["media"])
    assert len(media) == 2
    assert "caption" in media[0]
    assert "caption" not in media[1]


def test_facebook_publisher_attaches_multiple_uploaded_photos(monkeypatch, tmp_path):
    paths = []
    for name in ("first.png", "second.png"):
        path = tmp_path / name
        path.write_bytes(b"image")
        paths.append(str(path))
    calls = []

    class Response:
        def __init__(self, value):
            self.value = value

        def raise_for_status(self):
            return None

        def json(self):
            return self.value

    def fake_post(url, **kwargs):
        calls.append((url, kwargs))
        if url.endswith("/photos"):
            return Response({"id": f"photo-{len(calls)}"})
        return Response({"id": "post-73"})

    monkeypatch.setattr(platforms, "env", lambda key: {
        "FB_PAGE_ID": "page-id",
        "FB_PAGE_TOKEN": "page-token",
    }.get(key, ""))
    monkeypatch.setattr(platforms.httpx, "post", fake_post)
    story = {
        "image_path": paths[0],
        "image_paths": json.dumps(paths[1:]),
        "headline": "Headline",
        "hook": "Hook",
        "sources": "[]",
    }

    assert platforms.facebook(story, load_config().category_by_id(1)) == "post post-73"
    feed_call = calls[-1]
    assert feed_call[0].endswith("/feed")
    assert json.loads(feed_call[1]["data"]["attached_media[0]"]) == {"media_fbid": "photo-1"}
    assert json.loads(feed_call[1]["data"]["attached_media[1]"]) == {"media_fbid": "photo-2"}


def test_instagram_publisher_creates_carousel(monkeypatch, tmp_path):
    paths = []
    for name, color in (("first.png", "red"), ("second.png", "blue")):
        path = tmp_path / name
        Image.new("RGB", (20, 20), color).save(path)
        paths.append(str(path))
    calls = []

    class Response:
        def __init__(self, value):
            self.value = value

        def raise_for_status(self):
            return None

        def json(self):
            return self.value

    def fake_post(url, **kwargs):
        calls.append((url, kwargs))
        if url.endswith("/media"):
            data = kwargs["data"]
            if data.get("is_carousel_item"):
                return Response({"id": f"child-{len([c for c in calls if c[0].endswith('/media')])}"})
            return Response({"id": "carousel-74"})
        if url.endswith("/media_publish"):
            return Response({"id": "published-75"})
        raise AssertionError(url)

    monkeypatch.setattr(platforms, "env", lambda key: {
        "FB_PAGE_TOKEN": "page-token",
        "IG_USER_ID": "ig-id",
    }.get(key, ""))
    monkeypatch.setattr(platforms, "_public_image_url", lambda path, token: f"https://example.test/{path.name}")
    monkeypatch.setattr(platforms, "_wait_for_container", lambda container, token: None)
    monkeypatch.setattr(platforms.httpx, "post", fake_post)
    story = {
        "image_path": paths[0],
        "image_paths": json.dumps(paths[1:]),
        "headline": "Headline",
        "hook": "Hook",
        "sources": "[]",
    }

    assert platforms.instagram(story, load_config().category_by_id(1)) == "media published-75"
    child_calls = [call for call in calls if call[0].endswith("/media") and call[1]["data"].get("is_carousel_item")]
    carousel_call = [call for call in calls if call[0].endswith("/media") and call[1]["data"].get("media_type") == "CAROUSEL"][0]
    assert len(child_calls) == 2
    assert carousel_call[1]["data"]["children"] == "child-1,child-2"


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
    assert len(txt) <= 280 and txt.endswith("Not financial advice.") and "https://a.com/x" in txt
    assert "Not financial advice." in build_text({**story, "hook": "short"}, cfg.category_by_id(2))
    edited = build_text(
        {**story, "edited_text": "Editor headline\n\nEditor body"},
        cfg.category_by_id(2),
        "facebook",
    )
    assert edited.startswith("Editor headline\n\nEditor body\n\n")
    assert edited.endswith("Not financial advice.")


def test_post_format_links_disclosure_and_financial_note(monkeypatch):
    monkeypatch.setattr("app.post._shorten", lambda url: url)
    story = {
        "headline": "Bank raises rates",
        "hook": "",
        "sources": json.dumps([
            {"name": "bbc.com", "url": "https://news.google.com/rss/articles/CBMiW0FVX3lxTFB1X3l4"},
            {"name": "bbc.co.uk", "url": "https://www.bbc.co.uk/news/a?at_medium=RSS&at_campaign=rss&id=7"},
        ]),
        "visual_type": "editorial_illustration",
        "visual_credit": "OSTRACE",
        "visual_source_url": None,
        "visual_license_url": None,
    }
    cfg = load_config()
    text = build_text(story, cfg.category_by_id(1))
    assert text == (
        'Bank raises rates\n\n'
        '🔗 <a href="https://www.bbc.co.uk/news/a?id=7">bbc.co.uk</a>\n'
        'Illustration: OSTRACE'
    )
    assert build_text({**story, "headline": "Bitcoin falls 5%"}, cfg.category_by_id(1)).endswith(
        "Illustration: OSTRACE\nNot financial advice."
    )
    ai = build_text({**story, "visual_credit": "AI-generated with model"}, cfg.category_by_id(1))
    assert "AI illustration: OSTRACE" in ai


def test_link_cleaning_and_hook_grounding():
    from app.links import clean_url, display_sources
    from app.pipeline import grounded_hook

    assert clean_url("https://a.com/x?utm_source=t&id=3&fbclid=z#frag") == "https://a.com/x?id=3"
    google = {"name": "Reuters", "url": "https://news.google.com/rss/articles/CBMiW0FVX3lxTFB1X3l4"}
    assert display_sources([google]) == [{"name": "Reuters", "url": google["url"]}]
    assert display_sources([google, {"name": "x", "url": "https://www.bbc.com/n"}]) == [
        {"name": "bbc.com", "url": "https://www.bbc.com/n"}
    ]
    assert grounded_hook("The truce now runs to 2027", "Truce extended", "extended by six months") == ""
    assert grounded_hook("Truce extended by six months", "Truce extended by six months", "") == ""
    assert grounded_hook("Chip export curbs remain unresolved", "Truce extended", "export curbs") != ""


def test_visual_attribution_is_included_in_captions():
    story = {
        "headline": "Verified report",
        "hook": "A concise summary.",
        "sources": json.dumps([{"name": "News source", "url": "https://news.example/story"}]),
        "visual_type": "authentic_photo",
        "visual_credit": "Photographer Name",
        "visual_source_url": "https://commons.wikimedia.org/wiki/File:Example.jpg",
        "visual_license": "CC BY 4.0",
        "visual_license_url": "https://creativecommons.org/licenses/by/4.0/",
    }

    telegram = build_text(story, load_config().category_by_id(1))
    x_caption = build_text(story, load_config().category_by_id(1), "x")

    assert "AUTHENTIC PHOTO" in telegram
    assert "Photographer Name" in telegram
    assert "CC BY 4.0" in telegram
    assert "commons.wikimedia.org/wiki/File:Example.jpg" in telegram
    assert "Cropped and branded by OSTRACE" in telegram
    assert "creativecommons.org/licenses/by/4.0/" in telegram
    assert "AUTHENTIC PHOTO" in x_caption
    assert "creativecommons.org/licenses/by/4.0/" in x_caption
    assert len(x_caption) <= 280
    instagram = build_text(
        {**story, "headline": "Long headline " * 300},
        load_config().category_by_id(1),
        "instagram",
    )
    assert len(instagram) <= 2200
    assert "Photographer Name" in instagram
    assert "creativecommons.org/licenses/by/4.0/" in instagram

    story["visual_type"] = "editorial_illustration"
    story["visual_credit"] = "AI-generated with gemini-image-model"
    assert "AI illustration: OSTRACE" in build_text(
        story, load_config().category_by_id(1)
    )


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
