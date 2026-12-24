import base64
import re
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

TRACKING_PARAMS = {
    "at_medium", "at_campaign", "at_source", "at_custom1", "fbclid", "gclid", "igshid", "mc_cid",
    "mc_eid", "ocid", "cmpid", "ref", "ref_src", "referrer", "source", "taid", "oc", "guccounter",
}


def domain_of(url: str) -> str:
    host = urlparse(url).netloc.lower()
    return host[4:] if host.startswith("www.") else host


def is_google_news(url: str) -> bool:
    return domain_of(url) == "news.google.com"


def clean_url(url: str) -> str:
    """Remove tracking parameters and fragments; keep parameters that identify the article."""
    parts = urlparse(url)
    query = [
        (key, value) for key, value in parse_qsl(parts.query, keep_blank_values=True)
        if not key.lower().startswith("utm_") and key.lower() not in TRACKING_PARAMS
    ]
    return urlunparse(parts._replace(query=urlencode(query), fragment=""))


def unwrap_google_news(url: str) -> str | None:
    """Return the publisher URL when a Google News article id embeds it, otherwise None."""
    match = re.search(r"/articles/([A-Za-z0-9_-]+)", urlparse(url).path)
    if not match:
        return None
    token = match.group(1)
    try:
        decoded = base64.urlsafe_b64decode(token + "=" * (-len(token) % 4))
    except ValueError:
        return None
    found = re.search(rb"https?://[\x21-\x7e]+", decoded)
    return clean_url(found.group(0).decode("ascii")) if found else None


def display_sources(sources: list[dict], limit: int = 2) -> list[dict]:
    """Direct publisher links labelled with their real domain.

    Google News redirects are replaced when the publisher URL can be recovered. They are
    otherwise kept only when no direct link exists.
    """
    direct, redirects, seen = [], [], set()
    for source in sources:
        url = source.get("url") or ""
        if not url:
            continue
        if is_google_news(url):
            publisher = unwrap_google_news(url)
            if publisher:
                url = publisher
            else:
                redirects.append({"name": source.get("name") or "Source", "url": clean_url(url)})
                continue
        url = clean_url(url)
        domain = domain_of(url)
        if url in seen or domain in seen:
            continue
        seen.update({url, domain})
        direct.append({"name": domain, "url": url})
    return (direct or redirects)[:limit]
