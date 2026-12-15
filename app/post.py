import html
import json

from .config import Category
from .ingest.rss import domain_of


def _sources(story) -> list[dict]:
    out = []
    for s in json.loads(story["sources"] or "[]"):
        if isinstance(s, str):  # stories saved before sources had names
            s = {"name": domain_of(s), "url": s}
        out.append(s)
    return out


def build_text(story, cat: Category, platform: str = "telegram") -> str:
    """telegram -> HTML (parse_mode=HTML); other platforms -> plain text."""
    sources = _sources(story)
    parts = [story["headline"], story["hook"]]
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
        # Facebook auto-links bare domains; Google News redirects keep the feed name.
        labels = [s["name"] if "news.google." in s["url"] else domain_of(s["url"]) for s in sources[:3]]
    else:
        labels = [s["name"] for s in sources[:3]]
    return f"{head}\n\n🔗 {' · '.join(labels)}" if labels else head


def preview_text(story, cat: Category) -> str:
    flag = "⚠️ UNCONFIRMED" if story["unconfirmed"] else "✅ Verified"
    meta = html.escape(f"[{cat.name.upper()}] {flag}, confidence {story['confidence']:.2f}")
    return f"{meta}\n\n{build_text(story, cat)}"
