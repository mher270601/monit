"""Editorial visual generation, provenance, and selection."""
import logging
import time
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path

import httpx
from PIL import Image, ImageOps, UnidentifiedImageError

from .config import Config
from .db import connect
from .images import compose_editorial_card, market_asset, save_uploaded_image
from .llm import LLM
from .visual_sources import download_commons_image, search_commons

log = logging.getLogger(__name__)

STYLE_PROMPTS = {
    "editorial": "layered editorial collage with restrained geometric shapes and print texture",
    "schematic": "clean technical schematic with elegant lines, nodes, and abstract infrastructure",
    "abstract": "minimal abstract visualization with atmospheric light and confident negative space",
}

CATEGORY_PROMPTS = {
    1: "cybersecurity, network infrastructure, servers, or digital forensics",
    2: "markets and finance, using abstract shapes only, with no numerical data",
    3: "world affairs, diplomacy, and international institutions, without maps or borders",
}


def _image_from_bytes(data: bytes) -> Image.Image:
    try:
        with Image.open(BytesIO(data)) as source:
            if source.format not in {"JPEG", "PNG", "WEBP"}:
                raise ValueError("Only JPEG, PNG, and WebP visual assets are supported.")
            if source.width * source.height > 40_000_000:
                raise ValueError("The visual asset dimensions are too large.")
            source.load()
            return ImageOps.exif_transpose(source).convert("RGB")
    except UnidentifiedImageError as e:
        raise ValueError("The visual provider returned an unreadable image.") from e
    except OSError as e:
        raise ValueError("The visual provider image could not be decoded.") from e


def _insert_asset(story_id: int, path: str, visual_type: str, provider: str, **metadata) -> int:
    values = {
        "source_title": metadata.get("source_title"),
        "source_url": metadata.get("source_url"),
        "source_file_url": metadata.get("source_file_url"),
        "license_name": metadata.get("license_name"),
        "license_url": metadata.get("license_url"),
        "attribution": metadata.get("attribution"),
        "retrieved_at": int(time.time()),
        "style": metadata.get("style"),
        "model": metadata.get("model"),
        "prompt": metadata.get("prompt"),
        "modifications": metadata.get("modifications", "Cropped to square; OSTRACE branding and editorial text overlaid."),
        "license_status": metadata.get("license_status", "not_applicable"),
        "status": metadata.get("status", "candidate"),
        "created_by": metadata.get("created_by"),
        "raw_path": metadata.get("raw_path"),
        "source_date": metadata.get("source_date"),
    }
    with connect() as con:
        cur = con.execute(
            """INSERT INTO visual_assets
               (story_id, path, visual_type, provider, source_title, source_url, source_file_url,
                license_name, license_url, attribution, retrieved_at, style, model, prompt,
                modifications, license_status, status, created_by, raw_path, source_date)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                story_id, path, visual_type, provider, values["source_title"], values["source_url"],
                values["source_file_url"], values["license_name"], values["license_url"],
                values["attribution"], values["retrieved_at"], values["style"], values["model"],
                values["prompt"], values["modifications"], values["license_status"],
                values["status"], values["created_by"], values["raw_path"], values["source_date"],
            ),
        )
        return cur.lastrowid


def record_initial_visual(story_id: int, path: str, category: int, headline: str) -> int:
    asset_id = _insert_asset(
        story_id,
        path,
        "editorial_illustration",
        "OSTRACE",
        source_title="OSTRACE original graphic",
        attribution="OSTRACE",
        style={1: "network schematic", 2: "abstract market graphic", 3: "geopolitical globe"}.get(category, "editorial"),
        prompt=headline,
        status="selected",
        license_status="in_house",
    )
    return asset_id


def _generation_prompt(story, style: str) -> str:
    if style not in STYLE_PROMPTS:
        raise ValueError("Choose one of the available editorial visual styles.")
    category_hint = CATEGORY_PROMPTS.get(story["category"], "current affairs and technology")
    headline = " ".join((story["headline"] or story["title"] or "").split())[:220]
    asset = market_asset(headline) if story["category"] == 2 else None
    if asset == "bitcoin":
        visual_anchor = (
            "Make a distinctive gold Bitcoin coin with its recognizable B-and-double-stroke mark "
            "the main subject, supported by subtle blockchain nodes."
        )
    elif asset == "ethereum":
        visual_anchor = (
            "Make a faceted blue-violet Ethereum diamond token the main subject, with layered "
            "crystal facets and subtle blockchain nodes."
        )
    elif asset == "crypto":
        visual_anchor = (
            "Show a distinct crypto token and connected blockchain nodes, not a generic stock chart."
        )
    else:
        visual_anchor = (
            "Choose a concrete visual object suggested by the story theme, and make it the clear focal point; "
            "avoid reusing the same generic network, globe, or chart composition."
        )
    return (
        "Create a square 1:1 editorial illustration background for a professional international news outlet. "
        f"Broad subject: {category_hint}. Story theme, for inspiration only: {headline}. "
        f"Visual focal point: {visual_anchor} "
        f"Art direction: {STYLE_PROMPTS[style]}. Use dark navy, white, muted blue, and restrained red accents. "
        "This must be a clearly non-photorealistic illustration, never a documentary photograph or evidence. "
        "Do not depict a specific real-world event, identifiable politician or person, victim, uniformed combatant, "
        "battlefield, protest, explosion, destruction, or crime scene. Do not invent locations, borders, dates, "
        "statistics, charts with values, or factual labels. No words, headlines, flags, or watermarks. "
        "Only use the specified crypto asset mark when relevant; do not add unrelated logos. "
        "Use an abstract visual metaphor that communicates the broad topic without asserting details."
    )


def generate_illustration(cfg: Config, story, style: str, user_id: str) -> dict:
    prompt = _generation_prompt(story, style)
    llm = LLM(cfg.llm_model, cfg.max_llm_requests_per_day)
    raw_image = _image_from_bytes(llm.generate_image(prompt, cfg.visual_generation_model))
    raw_path = save_uploaded_image(raw_image, story["id"])
    path = compose_editorial_card(
        story["id"],
        story["category"],
        story["headline"],
        subtitle=story["hook"] or "",
        base_image=raw_image,
        visual_label="AI EDITORIAL ILLUSTRATION",
        credit=f"AI-generated illustration · {cfg.visual_generation_model}",
    )
    asset_id = _insert_asset(
        story["id"],
        path,
        "editorial_illustration",
        "Gemini",
        source_title=story["headline"],
        attribution=f"AI-generated with {cfg.visual_generation_model}",
        style=style,
        model=cfg.visual_generation_model,
        prompt=prompt,
        modifications="Generated as a non-photorealistic background; cropped to 1080x1080; OSTRACE text and branding overlaid.",
        license_status="ai_generated",
        created_by=user_id,
        raw_path=raw_path,
    )
    return get_visual_asset(asset_id)


def create_story_graphic(story, user_id: str) -> dict:
    path = compose_editorial_card(
        story["id"],
        story["category"],
        story["headline"],
        subtitle=story["hook"] or "",
        visual_label="EDITORIAL ILLUSTRATION",
        credit="OSTRACE original graphic",
    )
    asset_id = _insert_asset(
        story["id"],
        path,
        "editorial_illustration",
        "OSTRACE",
        source_title=story["headline"],
        attribution="OSTRACE",
        style="story-specific editorial illustration",
        prompt=story["headline"],
        license_status="in_house",
        created_by=user_id,
    )
    return get_visual_asset(asset_id)


def find_commons_visuals(story, offset: int, user_id: str, limit: int = 3) -> list[dict]:
    candidates = search_commons(story["headline"] or story["title"], offset=offset)
    visuals = []
    for candidate in candidates:
        try:
            raw_image = _image_from_bytes(download_commons_image(candidate["source_file_url"]))
            raw_path = save_uploaded_image(raw_image, story["id"])
            visual_type = "licensed_image_candidate"
            credit = f"{candidate['attribution']} · {candidate['license_name']}"
            path = compose_editorial_card(
                story["id"],
                story["category"],
                story["headline"],
                subtitle=story["hook"] or "",
                base_image=raw_image,
                visual_label="LICENSED IMAGE CANDIDATE",
                credit=credit,
            )
            asset_id = _insert_asset(
                story["id"],
                path,
                visual_type,
                "Wikimedia Commons",
                source_title=candidate["source_title"],
                source_url=candidate["source_url"],
                source_file_url=candidate["source_file_url"],
                license_name=candidate["license_name"],
                license_url=candidate["license_url"],
                attribution=candidate["attribution"],
                source_date=candidate["date_original"],
                style="licensed photograph",
                modifications="Cropped to 1080x1080; OSTRACE headline, label, and branding overlaid.",
                license_status="verified_reuse_license",
                created_by=user_id,
                raw_path=raw_path,
            )
            visuals.append(get_visual_asset(asset_id))
            if len(visuals) >= limit:
                break
        except (httpx.HTTPError, ValueError, OSError) as e:
            log.warning("Skipping Commons image candidate %s: %s", candidate.get("source_title"), e)
    return visuals


def get_visual_asset(asset_id: int) -> dict | None:
    with connect() as con:
        row = con.execute("SELECT * FROM visual_assets WHERE id=?", (asset_id,)).fetchone()
    return dict(row) if row else None


def select_visual(
    story_id: int, asset_id: int, user_id: str, selected_type: str | None = None
) -> bool:
    with connect() as con:
        story = con.execute(
            "SELECT status FROM stories WHERE id=?", (story_id,)
        ).fetchone()
        asset = con.execute(
            "SELECT * FROM visual_assets WHERE id=? AND story_id=?",
            (asset_id, story_id),
        ).fetchone()
        if (
            not story or story["status"] != "pending" or not asset
            or asset["status"] != "candidate"
            or asset["license_status"] not in {"verified_reuse_license", "ai_generated", "in_house"}
        ):
            return False
        visual_type = asset["visual_type"]
        if visual_type == "licensed_image_candidate":
            if selected_type not in {"authentic_photo", "archival_image"}:
                return False
            visual_type = selected_type
        elif visual_type == "editorial_illustration":
            if selected_type not in {None, "editorial_illustration"}:
                return False
        else:
            return False
        final_path = asset["path"]
        if visual_type in {"authentic_photo", "archival_image"}:
            raw_path = asset["raw_path"]
            if not raw_path or not Path(raw_path).is_file():
                raise ValueError("The original licensed image is no longer available for composition.")
            with Image.open(raw_path) as source:
                raw_image = ImageOps.exif_transpose(source).convert("RGB")
            label = "ARCHIVAL IMAGE" if visual_type == "archival_image" else "AUTHENTIC PHOTO"
            story_content = con.execute(
                "SELECT category, headline, hook FROM stories WHERE id=?",
                (story_id,),
            ).fetchone()
            final_path = compose_editorial_card(
                story_id,
                story_content["category"],
                story_content["headline"],
                subtitle=story_content["hook"] or "",
                base_image=raw_image,
                visual_label=label,
                credit=f"{asset['attribution']} · {asset['license_name']}",
            )
        con.execute(
            "UPDATE visual_assets SET status='superseded' WHERE story_id=? AND status='selected'",
            (story_id,),
        )
        con.execute(
            """UPDATE visual_assets SET status='selected', selected_at=?, created_by=?, path=?,
               modifications=? WHERE id=?""",
            (
                int(time.time()),
                user_id,
                final_path,
                asset["modifications"] + " Final visual approved by an editor.",
                asset_id,
            ),
        )
        con.execute("UPDATE visual_assets SET visual_type=? WHERE id=?", (visual_type, asset_id))
        con.execute(
            """UPDATE stories SET image_path=?, visual_asset_id=?, visual_type=?, visual_credit=?,
               visual_source_url=?, visual_license=?, visual_license_url=?
               WHERE id=? AND status='pending'""",
            (
                final_path, asset_id, visual_type, asset["attribution"],
                asset["source_url"], asset["license_name"], asset["license_url"], story_id,
            ),
        )
    return True


def clear_active_visual(con, story_id: int):
    story = con.execute("SELECT status FROM stories WHERE id=?", (story_id,)).fetchone()
    if not story or story["status"] != "pending":
        return
    con.execute(
        "UPDATE visual_assets SET status='superseded' WHERE story_id=? AND status='selected'",
        (story_id,),
    )
    con.execute(
        """UPDATE stories SET visual_asset_id=NULL, visual_type='admin_upload', visual_credit=NULL,
           visual_source_url=NULL, visual_license=NULL, visual_license_url=NULL WHERE id=?""",
        (story_id,),
    )


def candidate_caption(asset: dict) -> str:
    retrieved = datetime.fromtimestamp(asset["retrieved_at"], timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    label = {
        "licensed_image_candidate": (
            "LICENSED IMAGE CANDIDATE — verify it is a photo and relevant, then choose authentic or archival"
        ),
    }.get(asset["visual_type"], "EDITORIAL VISUAL CANDIDATE")
    if asset["visual_type"] == "editorial_illustration":
        label = (
            "AI EDITORIAL ILLUSTRATION CANDIDATE"
            if asset["provider"] == "Gemini"
            else "OSTRACE STORY-SPECIFIC ILLUSTRATION CANDIDATE"
        )
    lines = [label, asset["source_title"] or ""]
    if asset["attribution"]:
        lines.append(f"Credit: {asset['attribution']}")
    if asset.get("source_date"):
        lines.append(f"Source date: {asset['source_date']}")
    if asset["license_name"]:
        lines.append(f"License: {asset['license_name']} {asset['license_url'] or ''}".strip())
    if asset["source_url"]:
        lines.append(f"Source: {asset['source_url']}")
    lines.append(f"Retrieved: {retrieved}")
    lines.append(f"Changes: {asset['modifications']}")
    return "\n".join(line for line in lines if line)
