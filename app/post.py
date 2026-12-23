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


def _visual_disclosure(story) -> str:
    if "visual_type" not in story.keys():
        return ""
    visual_type = story["visual_type"]
    if visual_type == "editorial_illustration":
        origin = "AI-generated" if (story["visual_credit"] or "").startswith("AI-generated") else "OSTRACE"
        return f"Visual: {origin} editorial illustration, not documentary evidence."
    if visual_type not in {"authentic_photo", "archival_image"}:
        return ""
    label = "ARCHIVAL IMAGE" if visual_type == "archival_image" else "AUTHENTIC PHOTO"
    parts = [f"Image: {label}"]
    if story["visual_credit"]:
        parts.append(f"Credit: {story['visual_credit']}")
    if story["visual_license"]:
        parts.append(f"License: {story['visual_license']}")
    if story["visual_source_url"]:
        parts.append(f"Source: {story['visual_source_url']}")
    if story["visual_license_url"]:
        parts.append(f"License terms: {story['visual_license_url']}")
    parts.append("Cropped and branded by OSTRACE.")
    return ". ".join(parts)


def build_text(story, cat: Category, platform: str = "telegram") -> str:
    """telegram -> HTML (parse_mode=HTML); other platforms -> plain text."""
    sources = _sources(story)
    edited_text = story["edited_text"] if "edited_text" in story.keys() else None
    parts = [edited_text] if edited_text else [story["headline"], story["hook"]]
    if cat.disclaimer:
        parts.append(cat.disclaimer)
    visual = _visual_disclosure(story)
    if platform == "x":
        # Preserve image license/source attribution and a source link within X's limit.
        tail = "\n".join(([sources[0]["url"]] if sources else []) + ([visual] if visual else []))
        separator = "\n\n" if tail else ""
        budget = 280 - len(tail) - len(separator)
        if budget < 0:
            raise ValueError("Required image attribution is too long for X; choose another visual.")
        head = "\n\n".join(parts)
        if len(head) > budget:
            head = head[:max(0, budget - 1)].rstrip() + ("…" if budget else "")
        return f"{head}{separator}{tail}".strip()
    if platform == "telegram":
        head = "\n\n".join(html.escape(p) for p in parts)
        links = " · ".join(f'<a href="{html.escape(s["url"], quote=True)}">{html.escape(s["name"])}</a>' for s in sources[:3])
        image_info = ""
        if visual:
            if story["visual_source_url"] and story["visual_license_url"]:
                credit = html.escape(visual.split(". Source:", 1)[0])
                image_info = (
                    f"\n\n{credit}. "
                    f'<a href="{html.escape(story["visual_source_url"], quote=True)}">Image source</a> · '
                    f'<a href="{html.escape(story["visual_license_url"], quote=True)}">License</a>. '
                    "Cropped and branded by OSTRACE."
                )
            else:
                image_info = f"\n\n{html.escape(visual)}"
        source_info = f"\n\n🔗 {links}" if links else ""
        return f"{head}{image_info}{source_info}"
    head = "\n\n".join(parts)
    if platform == "facebook":
        if visual:
            head += f"\n\n{visual}"
        # Facebook can't hide a URL behind text, so show the exact article link, shortened.
        lines = [f"{s['name']}: {_shorten(s['url'])}" for s in sources[:2]]
        return f"{head}\n\n🔗 " + "\n".join(lines) if lines else head
    labels = [s["name"] for s in sources[:3]]
    tail_parts = ([visual] if visual else []) + ([f"🔗 {' · '.join(labels)}"] if labels else [])
    tail = "\n\n".join(tail_parts)
    if platform == "instagram":
        budget = 2200 - len(tail) - (2 if tail else 0)
        if budget < 0:
            raise ValueError("Required visual attribution is too long for Instagram.")
        if len(head) > budget:
            head = head[:max(0, budget - 1)].rstrip() + ("…" if budget else "")
    elif visual:
        head += f"\n\n{visual}"
    return f"{head}\n\n{tail}" if tail else head


def preview_text(story, cat: Category) -> str:
    flag = "⚠️ UNCONFIRMED" if story["unconfirmed"] else "✅ Verified"
    meta = html.escape(f"[{cat.name.upper()}] {flag}, confidence {story['confidence']:.2f}")
    return f"{meta}\n\n{build_text(story, cat)}"
