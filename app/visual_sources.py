"""Licensed editorial-image retrieval providers."""
import html
import re
from urllib.parse import urlparse

import httpx

COMMONS_API = "https://commons.wikimedia.org/w/api.php"
USER_AGENT = "OSTRACE/1.0 (editorial image search)"
MAX_DOWNLOAD_BYTES = 20 * 1024 * 1024


def _plain(value: dict | None) -> str:
    if not value:
        return ""
    text = re.sub(r"<[^>]*>", "", str(value.get("value", "")))
    return html.unescape(text).strip()


def _reusable_license(name: str) -> bool:
    normalized = " ".join(name.upper().split())
    return (
        normalized.startswith("PUBLIC DOMAIN")
        or normalized.startswith("CC0")
        or normalized in {"CC BY 2.0", "CC BY 3.0", "CC BY 4.0"}
    )


def _attribution_required(name: str) -> bool:
    return name.upper().startswith("CC BY ")


def search_commons(query: str, offset: int = 0, limit: int = 8) -> list[dict]:
    params = {
        "action": "query",
        "generator": "search",
        "gsrsearch": f"filetype:bitmap {query[:180]}",
        "gsrnamespace": 6,
        "gsrlimit": min(max(limit, 1), 10),
        "gsroffset": max(offset, 0),
        "prop": "imageinfo",
        "iiprop": "url|extmetadata|timestamp|mime|size",
        "iiurlwidth": 1400,
        "format": "json",
        "formatversion": 2,
    }
    response = httpx.get(
        COMMONS_API,
        params=params,
        headers={"User-Agent": USER_AGENT},
        timeout=30,
    )
    response.raise_for_status()
    payload = response.json()
    pages = payload.get("query", {}).get("pages", [])
    if not isinstance(pages, list):
        return []

    candidates = []
    for page in pages:
        info_list = page.get("imageinfo") or []
        if not info_list:
            continue
        info = info_list[0]
        metadata = info.get("extmetadata") or {}
        license_name = _plain(metadata.get("LicenseShortName"))
        license_url = _plain(metadata.get("LicenseUrl"))
        source_url = info.get("descriptionurl", "")
        image_url = info.get("thumburl", "")
        artist = _plain(metadata.get("Attribution")) or _plain(metadata.get("Artist"))
        if not _reusable_license(license_name):
            continue
        if _attribution_required(license_name) and not artist:
            continue
        license_parsed = urlparse(license_url)
        if (
            license_parsed.scheme != "https"
            or license_parsed.hostname != "creativecommons.org"
            or not source_url.startswith("https://commons.wikimedia.org/wiki/")
        ):
            continue
        parsed_image_url = urlparse(image_url)
        if parsed_image_url.scheme != "https" or parsed_image_url.hostname != "upload.wikimedia.org":
            continue
        candidates.append({
            "source_title": page.get("title", ""),
            "source_url": source_url,
            "source_file_url": image_url,
            "license_name": license_name,
            "license_url": license_url,
            "attribution": artist or "Wikimedia Commons contributor",
            "description": _plain(metadata.get("ImageDescription")),
            "date_original": _plain(metadata.get("DateTimeOriginal")),
            "mime": info.get("mime", ""),
            "size": info.get("size", 0),
        })
    return candidates


def download_commons_image(url: str) -> bytes:
    parsed = urlparse(url)
    if parsed.scheme != "https" or parsed.hostname != "upload.wikimedia.org":
        raise ValueError("The Commons API returned an unexpected image host.")
    content = bytearray()
    with httpx.stream(
        "GET", url, headers={"User-Agent": USER_AGENT}, timeout=45
    ) as response:
        response.raise_for_status()
        for chunk in response.iter_bytes():
            content.extend(chunk)
            if len(content) > MAX_DOWNLOAD_BYTES:
                raise ValueError("The Commons image exceeds the 20 MB download limit.")
    return bytes(content)
