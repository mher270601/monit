import json

from app import pipeline
from app import bot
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
    image = tmp_path / "preview.png"
    image.write_bytes(b"image")
    monkeypatch.setattr(bot, "admin_chat_ids", lambda: ["123", "456"])
    monkeypatch.setattr(
        bot,
        "_api",
        lambda method, **kw: sent_to.append(kw["data"]["chat_id"]) or {"message_id": len(sent_to)},
    )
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


def test_build_text_disclaimer_and_x_limit(monkeypatch, tmp_path):
    cfg = load_config()
    story = {"headline": "H" * 100, "hook": "W" * 300, "sources": json.dumps(["https://a.com/x", "https://b.com/y"])}
    txt = build_text(story, cfg.category_by_id(2), "x")
    assert len(txt) <= 280 and txt.endswith("https://a.com/x")
    assert "Not financial advice." in build_text({**story, "hook": "short"}, cfg.category_by_id(2))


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
