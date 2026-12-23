import json
import re
import uuid
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageOps

from .config import IMAGE_DIR

NAVY = (8, 18, 34)
BLUE = (91, 150, 195)
RED = (190, 61, 73)
ACCENTS = {1: (79, 156, 207), 2: (121, 165, 190), 3: (183, 91, 100)}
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


def market_asset(headline: str) -> str | None:
    if re.search(r"\b(bitcoin|btc)\b", headline, re.IGNORECASE):
        return "bitcoin"
    if re.search(r"\b(ethereum|etherium|ether|eth)\b", headline, re.IGNORECASE):
        return "ethereum"
    if re.search(r"\b(crypto|cryptocurrency|blockchain|token|stablecoin)\b", headline, re.IGNORECASE):
        return "crypto"
    return None


def _draw_bitcoin_motif(draw: ImageDraw.ImageDraw):
    cx, cy = 760, 420
    draw.ellipse((cx - 190, cy - 190, cx + 190, cy + 190), fill=(163, 112, 33, 45))
    draw.ellipse((cx - 164, cy - 164, cx + 164, cy + 164), fill=(185, 133, 44, 235))
    draw.ellipse((cx - 140, cy - 140, cx + 140, cy + 140), outline=(255, 220, 141, 210), width=7)
    draw.arc((cx - 154, cy - 154, cx + 154, cy + 154), 205, 335, fill=(255, 238, 186, 190), width=9)
    draw.text((cx - 68, cy - 128), "B", font=_font(220), fill=(255, 247, 220, 255))
    draw.line((cx - 39, cy - 126, cx - 39, cy + 128), fill=(255, 247, 220, 235), width=8)
    draw.line((cx + 24, cy - 126, cx + 24, cy + 128), fill=(255, 247, 220, 235), width=8)
    for x, y, radius in ((525, 300, 16), (985, 330, 13), (545, 545, 11), (965, 535, 16)):
        draw.ellipse((x - radius, y - radius, x + radius, y + radius), fill=(190, 145, 71, 160))


def _draw_ethereum_motif(draw: ImageDraw.ImageDraw):
    center_x = 760
    top, middle, bottom = 240, 415, 590
    left, right = 610, 910
    draw.ellipse((left - 38, top - 18, right + 38, bottom + 32), fill=(73, 78, 159, 42))
    draw.polygon(
        ((center_x, top), (right, middle), (center_x, bottom), (left, middle)),
        fill=(95, 105, 200, 190),
    )
    draw.polygon(
        ((center_x, top), (right, middle), (center_x, middle + 12)),
        fill=(163, 172, 245, 220),
    )
    draw.polygon(
        ((center_x, top), (center_x, middle + 12), (left, middle)),
        fill=(122, 136, 224, 225),
    )
    draw.polygon(
        ((left, middle + 17), (center_x, middle + 40), (right, middle + 17), (center_x, bottom)),
        fill=(61, 71, 156, 220),
    )
    draw.polygon(
        ((center_x, middle + 40), (right, middle + 17), (center_x, bottom)),
        fill=(104, 111, 190, 225),
    )
    draw.polygon(
        ((left, middle + 17), (center_x, middle + 40), (center_x, bottom)),
        fill=(79, 91, 178, 230),
    )
    for x, y, radius in ((540, 300, 12), (980, 290, 17), (555, 535, 17), (960, 555, 11)):
        draw.ellipse((x - radius, y - radius, x + radius, y + radius), fill=(135, 147, 226, 190))


def _draw_crypto_network(draw: ImageDraw.ImageDraw, accent: tuple[int, int, int]):
    center = (760, 420)
    nodes = [(760, 255), (900, 340), (880, 500), (760, 585), (620, 500), (620, 340)]
    for start, end in zip(nodes, nodes[1:] + nodes[:1]):
        draw.line((*start, *end), fill=(*accent, 130), width=5)
        draw.line((*center, *start), fill=(*BLUE, 115), width=3)
    draw.regular_polygon((center[0], center[1], 95), n_sides=6, rotation=30,
                         fill=(23, 54, 80, 235), outline=(*accent, 245), width=5)
    for x, y in nodes:
        draw.ellipse((x - 21, y - 21, x + 21, y + 21), fill=(*accent, 210))


def _draw_abstract_background(
    image: Image.Image,
    category: int,
    accent: tuple[int, int, int],
    headline: str = "",
):
    draw = ImageDraw.Draw(image, "RGBA")
    for x in range(0, 1080, 120):
        draw.line((x, 0, x, 1080), fill=(*BLUE, 18), width=1)
    for y in range(0, 1080, 120):
        draw.line((0, y, 1080, y), fill=(*BLUE, 18), width=1)

    if category == 1:
        nodes = [(200, 280), (440, 180), (660, 350), (875, 205), (365, 510), (760, 560)]
        for start, end in zip(nodes, nodes[1:] + nodes[:1]):
            draw.line((*start, *end), fill=(*accent, 120), width=3)
        for x, y in nodes:
            draw.ellipse((x - 12, y - 12, x + 12, y + 12), fill=(*accent, 225))
        for x in (185, 335, 485, 635, 785):
            draw.rounded_rectangle((x, 600, x + 70, 650), radius=8, outline=(*BLUE, 150), width=3)
            draw.line((x + 12, 618, x + 58, 618), fill=(*BLUE, 130), width=2)
            draw.line((x + 12, 632, x + 48, 632), fill=(*BLUE, 100), width=2)
    elif category == 2 and market_asset(headline) == "bitcoin":
        _draw_bitcoin_motif(draw)
    elif category == 2 and market_asset(headline) == "ethereum":
        _draw_ethereum_motif(draw)
    elif category == 2 and market_asset(headline) == "crypto":
        _draw_crypto_network(draw, accent)
    elif category == 2:
        for index, height in enumerate((170, 250, 210, 330, 290, 390, 345)):
            x = 170 + index * 110
            draw.rounded_rectangle(
                (x, 660 - height, x + 48, 660), radius=8, fill=(*accent, 72)
            )
        curve = [(135, 480), (300, 410), (450, 455), (580, 325), (730, 360), (930, 220)]
        draw.line(curve, fill=(*BLUE, 190), width=5, joint="curve")
        for x, y in curve:
            draw.ellipse((x - 7, y - 7, x + 7, y + 7), fill=(*BLUE, 255))
    else:
        draw.ellipse((235, 145, 845, 755), outline=(*accent, 130), width=4)
        draw.ellipse((365, 145, 715, 755), outline=(*BLUE, 95), width=3)
        draw.ellipse((235, 285, 845, 615), outline=(*BLUE, 95), width=3)
        draw.arc((275, 185, 805, 715), start=65, end=295, fill=(*accent, 120), width=3)
        for x, y in ((335, 345), (650, 290), (720, 505), (435, 580)):
            draw.ellipse((x - 7, y - 7, x + 7, y + 7), fill=(*RED, 230))


def _wrap_pixels(draw: ImageDraw.ImageDraw, text: str, font, max_width: int) -> list[str]:
    lines = []
    current = ""
    for word in text.split():
        if draw.textbbox((0, 0), word, font=font)[2] > max_width:
            if current:
                lines.append(current)
                current = ""
            lines.append(_trim_to_width(draw, word, font, max_width))
            continue
        candidate = f"{current} {word}".strip()
        if current and draw.textbbox((0, 0), candidate, font=font)[2] > max_width:
            lines.append(current)
            current = word
        else:
            current = candidate
    if current:
        lines.append(current)
    return lines


def _trim_to_width(draw: ImageDraw.ImageDraw, text: str, font, max_width: int) -> str:
    suffix = "…"
    text = text.rstrip(" .")
    while text and draw.textbbox((0, 0), text + suffix, font=font)[2] > max_width:
        text = text[:-1].rstrip()
    return text + suffix


def _line_height(draw: ImageDraw.ImageDraw, font) -> int:
    bounds = draw.textbbox((0, 0), "Ag", font=font)
    return bounds[3] - bounds[1] + 8


def _fit_text_layout(draw: ImageDraw.ImageDraw, headline: str, subtitle: str):
    title_top = 644
    subtitle_font = _font(25)
    subtitle_lines = _wrap_pixels(draw, subtitle.strip(), subtitle_font, 950) if subtitle else []
    if len(subtitle_lines) > 2:
        subtitle_lines = subtitle_lines[:2]
        subtitle_lines[-1] = _trim_to_width(draw, subtitle_lines[-1], subtitle_font, 950)

    for font_size in (72, 68, 64, 60, 56, 52, 48):
        font = _font(font_size)
        lines = _wrap_pixels(draw, headline.strip(), font, 960)
        if len(lines) > 3:
            continue
        line_height = _line_height(draw, font)
        required_height = (
            len(lines) * line_height
            + (14 if subtitle_lines else 0)
            + len(subtitle_lines) * 34
        )
        if title_top + required_height <= 965:
            subtitle_top = title_top + len(lines) * line_height + 6
            return font, lines, line_height, title_top, subtitle_font, subtitle_lines, subtitle_top

    font = _font(48)
    lines = _wrap_pixels(draw, headline.strip(), font, 960)[:3]
    if len(lines) == 3:
        lines[-1] = _trim_to_width(draw, lines[-1], font, 950)
    line_height = _line_height(draw, font)
    subtitle_top = title_top + len(lines) * line_height + 6
    return font, lines, line_height, title_top, subtitle_font, subtitle_lines, subtitle_top


def compose_editorial_card(
    story_id: int,
    category: int,
    headline: str,
    subtitle: str = "",
    base_image: Image.Image | None = None,
    visual_label: str = "EDITORIAL ILLUSTRATION",
    credit: str = "",
) -> str:
    size = 1080
    accent = ACCENTS.get(category, BLUE)
    if base_image is None:
        image = Image.new("RGB", (size, size), NAVY)
        _draw_abstract_background(image, category, accent, headline)
    else:
        image = ImageOps.fit(base_image.convert("RGB"), (size, size), method=Image.Resampling.LANCZOS)
        image = Image.blend(image, Image.new("RGB", (size, size), NAVY), 0.18)

    shade = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    shade_draw = ImageDraw.Draw(shade)
    for y in range(560, size):
        alpha = int(38 + 205 * (y - 560) / (size - 560))
        shade_draw.line((0, y, size, y), fill=(*NAVY, alpha))
    image = Image.alpha_composite(image.convert("RGBA"), shade)
    draw = ImageDraw.Draw(image)

    draw.rounded_rectangle((52, 48, 365, 142), radius=20, fill=(*NAVY, 238))
    draw.text((76, 55), "OSTRACE", font=_font(38), fill=(248, 250, 252, 255))
    draw.text((78, 108), "NEWS  /  INTELLIGENCE", font=_font(13), fill=(163, 187, 207, 255))

    label_font = _font(20)
    label_width = draw.textbbox((0, 0), visual_label, font=label_font)[2]
    draw.rounded_rectangle((size - label_width - 104, 57, size - 48, 103), radius=16, fill=(*NAVY, 226))
    draw.rounded_rectangle((size - label_width - 91, 72, size - label_width - 79, 88), radius=5, fill=(*RED, 255))
    draw.text((size - label_width - 67, 68), visual_label, font=label_font, fill=(240, 244, 248, 255))
    draw.text((58, 170), LABELS.get(category, "NEWS"), font=_font(29), fill=(*accent, 255))
    draw.rounded_rectangle((58, 220, 1000, 226), radius=3, fill=(*accent, 180))

    font, lines, line_height, title_top, subtitle_font, subtitle_lines, subtitle_top = (
        _fit_text_layout(draw, headline, subtitle)
    )

    y = title_top
    for line in lines:
        draw.text((58, y), line, font=font, fill=(250, 251, 253, 255))
        y += line_height

    if subtitle_lines:
        for line in subtitle_lines:
            draw.text((60, subtitle_top), line, font=subtitle_font, fill=(190, 207, 220, 255))
            subtitle_top += 34

    draw.rectangle((58, 1002, 1000, 1006), fill=(*accent, 190))
    if credit:
        credit_font = _font(17)
        credit_text = credit
        if draw.textbbox((0, 0), credit_text, font=credit_font)[2] > 940:
            credit_text = _trim_to_width(draw, credit_text, credit_font, 940)
        draw.text((60, 1018), credit_text, font=credit_font, fill=(209, 220, 229, 255))

    return save_uploaded_image(image.convert("RGB"), story_id)


def make_card(story_id: int, category: int, headline: str, subtitle: str = "") -> str:
    return compose_editorial_card(
        story_id,
        category,
        headline,
        subtitle=subtitle,
        visual_label="EDITORIAL ILLUSTRATION",
        credit="OSTRACE original graphic",
    )
