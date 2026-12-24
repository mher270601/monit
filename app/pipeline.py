import json
import logging
import re
from . import bot, publishers
from .cluster import similarity, tokens
from .config import Config
from .db import connect, now
from .images import make_card
from .ingest.rss import fetch_rss
from .ingest.telegram import fetch_telegram
from .llm import DailyQuotaExceeded, LLM
from .search import corroborate
from .visuals import record_initial_visual

log = logging.getLogger(__name__)
SIMILAR = 0.4

CLASSIFY_PROMPT = """You triage news for a channel with three categories:
1 = cybersecurity, networking, vulnerabilities, hacking, programming
2 = stocks, investment, markets, money
3 = world news and wars, including drones and new military technology
Reject: celebrity/entertainment news, opinion/editorial pieces, pure rumors or speculation,
ads, listicles, tutorials. Accept credible reports of events, even if unconfirmed.
Return JSON: {{"relevant": bool, "category": 1|2|3|null}}

Title: {title}
Text: {text}"""

WRITE_PROMPT = """You are a careful news editor. Verify and write a post for category {cat} ({name}).
Tone: {tone}.

Our collected sources (title / domain / snippet):
{sources}

Independent coverage found by search (title / domain):
{corroboration}

Tasks:
1. Decide if the core claim is confirmed by multiple independent sources and consistent. {strict}
2. Write a headline: UNDER 12 WORDS, leading with the most surprising or impactful fact, with concrete
   numbers and names. No clickbait, no exaggeration, no false urgency. If the story is not firmly
   confirmed use wording like "reportedly". Plain text only, no emojis, no trailing period.
3. Write "hook": ONE short sentence that adds a NEW fact, consequence or context found in the sources above
   and is NOT already in the headline. Never restate the headline. Do not invent dates, numbers,
   figures or conclusions. If the sources hold nothing new to add, return an empty string "".
4. "safe": false if writing the story would require exploit code or step-by-step attack details
   (the post itself must only describe impact, affected products and mitigations, never how to attack).
5. "intrigue_level": 0, 1, 2 or 3, shown as that many exclamation marks. 0 = ordinary news (the vast
   majority: agreements, routine updates, analysis, incremental developments). 1 = notable, with real
   impact on readers. 2 = very high impact. 3 = rare, exceptional (e.g. a massive breach, a market
   crash, a major escalation). Never inflate importance.
Use ONLY facts from the sources above. Do not invent numbers or names.
Return JSON: {{"confirmed": bool, "unconfirmed_wording": bool, "confidence": 0..1,
"headline": str, "hook": str, "safe": bool, "intrigue_level": int, "reason": str}}"""

STRICT3 = ("This is war/military news: be very strict. Require reputable, independent outlets and "
           "consistent details; treat claims from a party to the conflict as unconfirmed.")


def ingest(cfg: Config):
    n = fetch_rss(cfg.rss, cfg.story_ttl_hours)
    n += fetch_telegram(cfg.telegram_channels, cfg.story_ttl_hours)
    log.info("ingested %d new items", n)


def classify_new(cfg: Config, llm: LLM):
    with connect() as con:
        items = con.execute(
            "SELECT * FROM items WHERE status='new' ORDER BY published DESC LIMIT ?", (cfg.max_items_per_cycle,)
        ).fetchall()
    for it in items:
        try:
            r = llm.json(CLASSIFY_PROMPT.format(title=it["title"], text=(it["text"] or "")[:1500]))
        except DailyQuotaExceeded as e:
            log.info("%s; classification will resume after the daily reset", e)
            break
        except Exception as e:
            log.warning("classify failed for item %s: %s", it["id"], e)
            continue
        cat = r.get("category")
        try:
            with connect() as con:
                if not r.get("relevant") or cfg.category_by_id(cat or 0) is None:
                    con.execute("UPDATE items SET status='skipped' WHERE id=?", (it["id"],))
                    continue
                story_id = _find_or_create_story(con, cfg, it, cat, llm)
                con.execute("UPDATE items SET status='clustered', story_id=? WHERE id=?", (story_id, it["id"]))
        except DailyQuotaExceeded as e:
            log.info("%s; classification will resume after the daily reset", e)
            break


MERGE_PROMPT = """Is the new news item about the SAME specific event/story as one of the existing stories?
Return JSON: {{"same_as": <existing story id or null>}}. Be strict: related topics are not the same event.

New item: {title}
Existing stories:
{existing}"""


def _find_or_create_story(con, cfg: Config, it, cat: int, llm: LLM | None = None) -> int:
    cutoff = now() - cfg.story_ttl_hours * 3600
    rows = con.execute("SELECT id, title FROM stories WHERE category=? AND created>?", (cat, cutoff)).fetchall()
    for s in rows:
        if similarity(s["title"], it["title"]) >= SIMILAR:
            return s["id"]
    if llm is not None:
        mine = tokens(it["title"])
        cands = [s for s in rows if mine & tokens(s["title"])][:10]
        if cands:
            try:
                # Release the read transaction before LLM.json writes its request counter.
                con.commit()
                r = llm.json(MERGE_PROMPT.format(
                    title=it["title"], existing="\n".join(f"{s['id']}: {s['title']}" for s in cands)))
                if r.get("same_as") in {s["id"] for s in cands}:
                    return r["same_as"]
            except DailyQuotaExceeded:
                raise
            except Exception as e:
                log.warning("merge check failed: %s", e)
    cur = con.execute("INSERT INTO stories(category,title,created) VALUES(?,?,?)", (cat, it["title"], now()))
    return cur.lastrowid


def grounded_hook(hook: str, headline: str, source_text: str) -> str:
    """Keep a hook only if it adds information and every figure in it appears in the sources."""
    hook = (hook or "").strip()
    if not hook or similarity(hook, headline) >= 0.6:
        return ""
    for figure in re.findall(r"\d[\d,.]*", hook):
        if figure.rstrip(".,") not in source_text:
            return ""
    return hook


def _write(llm: LLM, cat, sources_txt: str, corr_txt: str) -> dict | None:
    prompt = WRITE_PROMPT.format(cat=cat.id, name=cat.name, tone=cat.tone, sources=sources_txt,
                                 corroboration=corr_txt, strict=STRICT3 if cat.id == 3 else "")
    for _ in range(2):
        r = llm.json(prompt)
        if len((r.get("headline") or "").split()) < 12:
            return r
        prompt += "\nYour previous headline was too long. It MUST be under 12 words."
    return None


def verify_stories(cfg: Config, llm: LLM):
    ttl = cfg.story_ttl_hours * 3600
    with connect() as con:
        stories = con.execute("SELECT * FROM stories WHERE status='collecting'").fetchall()
    for s in stories:
        cat = cfg.category_by_id(s["category"])
        if now() - s["created"] > ttl:
            _set(s["id"], status="expired")
            continue
        with connect() as con:
            items = con.execute("SELECT * FROM items WHERE story_id=?", (s["id"],)).fetchall()
        corr = corroborate(s["title"])
        domains = {i["domain"] for i in items} | {c["domain"] for c in corr}
        if len(domains) < cat.min_sources:
            continue  # retried next cycle until it expires
        src_txt = "\n".join(f"- {i['title']} / {i['domain']} / {(i['text'] or '')[:400]}" for i in items[:8])
        corr_txt = "\n".join(f"- {c['title']} / {c['domain']}" for c in corr[:10]) or "(none)"
        try:
            r = _write(llm, cat, src_txt, corr_txt)
        except DailyQuotaExceeded as e:
            log.info("%s; verification will resume after the daily reset", e)
            break
        except Exception as e:
            log.warning("write failed for story %s: %s", s["id"], e)
            continue
        if not r:
            continue
        conf = float(r.get("confidence") or 0)
        if not r.get("safe", False):
            _set(s["id"], status="rejected", note="unsafe content")
            continue
        if not r.get("confirmed") or conf < cat.min_confidence:
            continue  # may be confirmed later by more coverage
        urls, seen = [], set()
        for i in items:
            name = i["source"] if "google.com" in i["domain"] else i["domain"]
            if i["url"] not in seen and len(urls) < 3:
                seen.add(i["url"])
                urls.append({"name": name, "url": i["url"]})
        if len(urls) < 2:
            urls += [{"name": c["domain"], "url": c["url"]} for c in corr[:1] if c["url"]]
        headline = r["headline"].strip()
        source_text = " ".join(f"{i['title']} {i['text'] or ''}" for i in items)
        hook = grounded_hook(r.get("hook"), headline, source_text)
        try:
            level = max(0, min(3, int(r.get("intrigue_level") or 0)))
        except (TypeError, ValueError):
            level = 0
        if level:
            headline = f"{'❗️' * level} {headline}"
        image = make_card(s["id"], cat.id, headline, subtitle=hook)
        visual_asset_id = record_initial_visual(s["id"], image, cat.id, headline)
        _set(s["id"], status="pending", headline=headline, hook=hook,
             confidence=conf, unconfirmed=int(bool(r.get("unconfirmed_wording"))),
             image_path=image, sources=json.dumps(urls), visual_asset_id=visual_asset_id,
             visual_type="editorial_illustration", visual_credit="OSTRACE",
             visual_source_url=None, visual_license=None, visual_license_url=None)
        log.info("story %s ready: %s", s["id"], r["headline"])


def _set(story_id: int, **fields):
    cols = ", ".join(f"{k}=?" for k in fields)
    with connect() as con:
        con.execute(f"UPDATE stories SET {cols} WHERE id=?", (*fields.values(), story_id))


def dispatch_pending(cfg: Config):
    with connect() as con:
        stories = con.execute("SELECT * FROM stories WHERE status='pending' AND approval_msg_id IS NULL").fetchall()
    for s in stories:
        cat = cfg.category_by_id(s["category"])
        msg_id = bot.send_approval(s, cat)
        _set(s["id"], approval_msg_id=msg_id)


def cycle(cfg: Config, llm: LLM):
    ingest(cfg)
    classify_new(cfg, llm)
    verify_stories(cfg, llm)
    dispatch_pending(cfg)
