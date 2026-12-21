import html
import json

import httpx

from .config import Category
from .ingest.rss import domain_of


def _sources(story) -> list[dict]:
    out = []
    for s in json.loads(story["sources"] or "[]"):
        if isinstance(s, str):  # stories saved before sources had names
            s = {"name": domain_of(s), "url": s}
        out.append(s)
    return out


def _shorten(url: str) -> str:
    try:
        r = httpx.get("https://is.gd/create.php", params={"format": "simple", "url": url}, timeout=10)
        if r.status_code == 200 and r.text.startswith("http"):
            return r.text.strip()
    except httpx.HTTPError:
        pass
    return url


def build_text(story, cat: Category, platform: str = "telegram") -> str:
    """telegram -> HTML (parse_mode=HTML); other platforms -> plain text."""
    sources = _sources(story)
    edited_text = story["edited_text"] if "edited_text" in story.keys() else None
    parts = [edited_text] if edited_text else [story["headline"], story["hook"]]
    if cat.disclaimer:
        parts.append(cat.disclaimer)
    if platform == "x":
        # X counts any URL as 23 chars; keep one source link.
        link = sources[0]["url"] if sources else ""
        head = "\n\n".join(parts)[:280 - (24 if link else 0)]
        return f"{head}\n{link}".strip()
    if platform == "telegram":
        head = "\n\n".join(html.escape(p) for p in parts)
        links = " · ".join(f'<a href="{html.escape(s["url"], quote=True)}">{html.escape(s["name"])}</a>' for s in sources[:3])
        return f"{head}\n\n🔗 {links}" if links else head
    head = "\n\n".join(parts)
    if platform == "facebook":
        # Facebook can't hide a URL behind text, so show the exact article link, shortened.
        lines = [f"{s['name']}: {_shorten(s['url'])}" for s in sources[:2]]
        return f"{head}\n\n🔗 " + "\n".join(lines) if lines else head
    labels = [s["name"] for s in sources[:3]]
    return f"{head}\n\n🔗 {' · '.join(labels)}" if labels else head


def preview_text(story, cat: Category) -> str:
    flag = "⚠️ UNCONFIRMED" if story["unconfirmed"] else "✅ Verified"
    meta = html.escape(f"[{cat.name.upper()}] {flag}, confidence {story['confidence']:.2f}")
    return f"{meta}\n\n{build_text(story, cat)}"
