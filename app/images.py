import json
import textwrap
import uuid
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from .config import IMAGE_DIR

COLORS = {1: (200, 30, 45), 2: (20, 130, 80), 3: (40, 70, 140)}
LABELS = {1: "CYBERSECURITY", 2: "MARKETS", 3: "WORLD"}
FONTS = [
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "C:/Windows/Fonts/arialbd.ttf",
    "DejaVuSans-Bold.ttf",
]
MAX_IMAGES = 10
MAX_IMAGE_FILE_BYTES = 10 * 1024 * 1024


def image_paths(story) -> list[str]:
    try:
        extra = json.loads(story["image_paths"] or "[]")
    except (KeyError, TypeError, json.JSONDecodeError):
        extra = []
    if not isinstance(extra, list):
        extra = []
    primary = story["image_path"]
    paths = [primary] if primary else []
    for path in extra:
        if isinstance(path, str) and path and path not in paths:
            paths.append(path)
    if len(paths) > MAX_IMAGES:
        raise ValueError(f"A post can have at most {MAX_IMAGES} images")
    return paths


def save_uploaded_image(image: Image.Image, story_id: int) -> str:
    IMAGE_DIR.mkdir(parents=True, exist_ok=True)
    target = IMAGE_DIR / f"story_{story_id}_{uuid.uuid4().hex}.png"
    temporary = target.with_suffix(".tmp.png")
    try:
        image.save(temporary, format="PNG")
        if temporary.stat().st_size > MAX_IMAGE_FILE_BYTES:
            raise ValueError("The processed image is too large; use a smaller photo.")
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)
    return str(target)


def _font(size: int):
    for p in FONTS:
        try:
            return ImageFont.truetype(p, size)
        except OSError:
            continue
    return ImageFont.load_default(size)


def make_card(story_id: int, category: int, headline: str) -> str:
    IMAGE_DIR.mkdir(parents=True, exist_ok=True)
    size = 1080
    img = Image.new("RGB", (size, size), (18, 20, 26))
    d = ImageDraw.Draw(img)
    color = COLORS.get(category, (80, 80, 80))
    d.rectangle([0, 0, size, 28], fill=color)
    d.text((70, 110), LABELS.get(category, "NEWS"), font=_font(44), fill=color)

    font = _font(78)
    lines = textwrap.wrap(headline, width=20)[:8]
    y = 240
    for line in lines:
        d.text((70, y), line, font=font, fill=(255, 255, 255))
        y += 100
    path = IMAGE_DIR / f"story_{story_id}.png"
    img.save(path)
    return str(path)
