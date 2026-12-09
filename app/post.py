import json

from .config import Category


def build_text(story, cat: Category, platform: str = "telegram") -> str:
    sources = json.loads(story["sources"] or "[]")
    parts = [story["headline"], story["hook"]]
    if cat.disclaimer:
        parts.append(cat.disclaimer)
    head = "\n\n".join(parts)
    if platform == "x":
        # X counts any URL as 23 chars; keep one source link.
        link = sources[0] if sources else ""
        room = 280 - (24 if link else 0)
        head = head[:room]
        return f"{head}\n{link}".strip()
    src = "\n".join(sources[:3])
    return f"{head}\n\nSource{'s' if len(sources) > 1 else ''}:\n{src}" if src else head


def preview_text(story, cat: Category) -> str:
    flag = "⚠️ UNCONFIRMED" if story["unconfirmed"] else "✅ Verified"
    meta = f"[{cat.name.upper()}] {flag}, confidence {story['confidence']:.2f}"
    return f"{meta}\n\n{build_text(story, cat)}"[:1020]
