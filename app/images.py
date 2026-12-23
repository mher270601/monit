import json
import math
import re
import uuid
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageOps

from .config import IMAGE_DIR

NAVY = (8, 18, 34)
BLUE = (91, 150, 195)
RED = (190, 61, 73)
ART_TOP = 238
ART_BOTTOM = 620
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
    symbol_font = _font(220)
    bounds = draw.textbbox((0, 0), "B", font=symbol_font)
    symbol_x = cx - (bounds[0] + bounds[2]) / 2
    symbol_y = cy - (bounds[1] + bounds[3]) / 2
    draw.text((symbol_x, symbol_y), "B", font=symbol_font, fill=(255, 247, 220, 255))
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


def _draw_cyber_motif(draw: ImageDraw.ImageDraw, accent: tuple[int, int, int], headline: str):
    nodes = [(500, 335), (600, 270), (890, 275), (1010, 360), (930, 525), (545, 530)]
    for start, end in zip(nodes, nodes[1:] + nodes[:1]):
        draw.line((*start, *end), fill=(*accent, 100), width=4)
    for x, y in nodes:
        draw.ellipse((x - 9, y - 9, x + 9, y + 9), fill=(*BLUE, 225))

    cx, cy = 760, 410
    chip = (
        (cx - 78, cy - 105), (cx + 78, cy - 105), (cx + 118, cy - 55),
        (cx + 118, cy + 60), (cx + 76, cy + 106), (cx - 76, cy + 106),
        (cx - 118, cy + 60), (cx - 118, cy - 55),
    )
    draw.polygon(
        chip,
        fill=(15, 34, 55, 245),
        outline=(*accent, 235),
    )
    for offset in (-65, -25, 25, 65):
        draw.line((cx - 148, cy + offset, cx - 118, cy + offset), fill=(*BLUE, 220), width=5)
        draw.line((cx + 118, cy + offset, cx + 148, cy + offset), fill=(*BLUE, 220), width=5)

    if re.search(r"\b(breach|ransomware|malware|stolen|leak|phishing)\b", headline, re.IGNORECASE):
        draw.arc((cx - 42, cy - 50, cx + 42, cy + 44), 180, 360, fill=(211, 171, 98, 255), width=14)
        draw.polygon(
            ((cx - 58, cy + 2), (cx + 58, cy + 2), (cx + 58, cy + 54),
             (cx + 35, cy + 78), (cx - 35, cy + 78), (cx - 58, cy + 54)),
            fill=(174, 54, 65, 245),
            outline=(244, 154, 151, 240),
        )
        draw.ellipse((cx - 10, cy + 17, cx + 10, cy + 37), fill=(255, 239, 213, 255))
        draw.line((cx, cy + 33, cx, cy + 57), fill=(255, 239, 213, 255), width=8)
    else:
        draw.polygon(
            ((cx, cy - 61), (cx + 64, cy - 32), (cx + 55, cy + 35),
             (cx, cy + 78), (cx - 55, cy + 35), (cx - 64, cy - 32)),
            fill=(27, 74, 103, 255),
            outline=(*BLUE, 255),
        )
        draw.line((cx - 25, cy + 5, cx - 4, cy + 27, cx + 33, cy - 18),
                  fill=(178, 221, 236, 255), width=9, joint="curve")


def _draw_market_chart(draw: ImageDraw.ImageDraw, accent: tuple[int, int, int]):
    baseline = 555
    for index, (height, variation) in enumerate(((110, 30), (165, 0), (130, 25), (215, 8), (178, 35), (260, 2))):
        x = 485 + index * 75
        top = baseline - height
        draw.line((x + 17, top - variation, x + 17, baseline + 10), fill=(*BLUE, 145), width=4)
        draw.ellipse((x + 8, top - variation - 9, x + 26, top - variation + 9), fill=(*accent, 210))
    points = [(460, 450), (560, 405), (640, 430), (735, 342), (825, 365), (955, 285)]
    draw.line(points, fill=(*BLUE, 220), width=6, joint="curve")
    for x, y in points:
        draw.ellipse((x - 7, y - 7, x + 7, y + 7), fill=(205, 230, 242, 255))
    for x, y, radius in ((440, 300, 28), (995, 495, 22), (520, 545, 14)):
        draw.ellipse((x - radius, y - radius, x + radius, y + radius),
                     fill=(149, 178, 197, 50), outline=(*accent, 170), width=4)


TOPICS = (
    ("messaging", r"whatsapp|telegram|signal|messag|\bchats?\b|messenger|imessage"),
    ("quantum", r"quantum|encrypt|cryptograph"),
    ("ai", r"\bai\b|artificial intelligence|\bllms?\b|chatgpt|openai|gemini|neural|robot|\bgpus?\b|nvidia|chip|semiconductor"),
    ("cloud", r"cloud|data cent|server|database|\baws\b|azure|outage"),
    ("space", r"satellite|\bspace|nasa|rocket|orbit|spacex"),
    ("energy", r"\boil\b|\bgas\b|opec|energy|crude|pipeline"),
    ("gold", r"\bgold\b|silver|commodit"),
    ("government", r"election|\bvote|parliament|congress|senate|president|government|sanction|treaty|summit|\bun\b|nato|\beu\b"),
    ("conflict", r"\bwar\b|military|missile|attack|strike|troops|ceasefire|invasion|\barmy\b|drone"),
)
TOPIC_ACCENTS = {
    "messaging": (74, 170, 150),
    "quantum": (143, 124, 222),
    "ai": (82, 198, 222),
    "cloud": (96, 160, 214),
    "space": (118, 128, 230),
    "energy": (224, 146, 62),
    "gold": (222, 175, 70),
    "government": (130, 164, 198),
    "conflict": (200, 78, 88),
}


def story_topic(headline: str) -> str | None:
    for topic, pattern in TOPICS:
        if re.search(pattern, headline, re.IGNORECASE):
            return topic
    return None


def _ellipse_points(cx, cy, a, b, angle=0.0, start=0, end=360, steps=96):
    rotation = math.radians(angle)
    points = []
    for i in range(steps + 1):
        t = math.radians(start + (end - start) * i / steps)
        x, y = a * math.cos(t), b * math.sin(t)
        points.append((cx + x * math.cos(rotation) - y * math.sin(rotation),
                       cy + x * math.sin(rotation) + y * math.cos(rotation)))
    return points


def _arrow(draw, start, control, end, color, width=7):
    points = []
    for i in range(41):
        t = i / 40
        points.append(((1 - t) ** 2 * start[0] + 2 * (1 - t) * t * control[0] + t * t * end[0],
                       (1 - t) ** 2 * start[1] + 2 * (1 - t) * t * control[1] + t * t * end[1]))
    draw.line(points, fill=color, width=width, joint="curve")
    angle = math.atan2(end[1] - points[-3][1], end[0] - points[-3][0])
    tip = (end[0] + 18 * math.cos(angle), end[1] + 18 * math.sin(angle))
    left = (end[0] + 20 * math.cos(angle + 2.4), end[1] + 20 * math.sin(angle + 2.4))
    right = (end[0] + 20 * math.cos(angle - 2.4), end[1] + 20 * math.sin(angle - 2.4))
    draw.polygon((tip, left, right), fill=color)


def _draw_messaging_motif(draw, accent, headline):
    draw.ellipse((590, 280, 930, 480), fill=(22, 58, 90, 240), outline=(*accent, 240), width=5)
    draw.polygon(((650, 450), (622, 535), (728, 470)), fill=(22, 58, 90, 240), outline=(*accent, 240))
    draw.ellipse((800, 440, 1000, 580), fill=(*accent, 205))
    draw.polygon(((950, 570), (980, 610), (905, 578)), fill=(*accent, 205))
    for x in (860, 900, 940):
        draw.ellipse((x - 9, 502, x + 9, 520), fill=(236, 246, 244, 255))
    if re.search(r"encrypt|private|secur|quantum", headline, re.IGNORECASE):
        draw.arc((724, 303, 796, 385), 180, 360, fill=(226, 238, 246, 255), width=11)
        draw.polygon(((706, 365), (814, 365), (826, 432), (694, 432)), fill=(226, 238, 246, 255))
        draw.ellipse((751, 385, 769, 403), fill=(22, 58, 90, 255))
        draw.line((760, 396, 760, 418), fill=(22, 58, 90, 255), width=7)
    else:
        for x in (700, 760, 820):
            draw.ellipse((x - 14, 366, x + 14, 394), fill=(*accent, 255))
    for x, y, r in ((530, 330, 10), (560, 520, 14), (1010, 400, 9)):
        draw.ellipse((x - r, y - r, x + r, y + r), fill=(*accent, 150))


def _draw_quantum_motif(draw, accent, headline):
    cx, cy = 760, 430
    for angle in (0, 60, 120):
        draw.line(_ellipse_points(cx, cy, 200, 72, angle), fill=(*accent, 210), width=4)
    for angle, t in ((0, 30), (60, 150), (120, 250), (0, 210), (60, 320), (120, 80)):
        x, y = _ellipse_points(cx, cy, 200, 72, angle, t, t, 1)[0]
        draw.ellipse((x - 11, y - 11, x + 11, y + 11), fill=(235, 240, 255, 255))
    draw.ellipse((cx - 58, cy - 58, cx + 58, cy + 58), fill=(*accent, 70))
    draw.ellipse((cx - 36, cy - 36, cx + 36, cy + 36), fill=(*accent, 255))
    draw.ellipse((cx - 14, cy - 14, cx + 14, cy + 14), fill=(238, 240, 255, 255))


def _draw_ai_motif(draw, accent, headline):
    layers = [(540, 3), (660, 4), (780, 4), (900, 3)]
    nodes = [[(x, 430 + (i - (count - 1) / 2) * 92) for i in range(count)] for x, count in layers]
    for left, right in zip(nodes, nodes[1:]):
        for a in left:
            for b in right:
                draw.line((*a, *b), fill=(*accent, 70), width=2)
    for column, layer in enumerate(nodes):
        for row, (x, y) in enumerate(layer):
            hot = (column + row) % 3 == 0
            draw.ellipse((x - 30, y - 30, x + 30, y + 30), fill=(*accent, 50 if hot else 25))
            draw.ellipse((x - 17, y - 17, x + 17, y + 17), fill=(*accent, 255 if hot else 150))


def _draw_cloud_motif(draw, accent, headline):
    fill = (31, 74, 112, 245)
    for box in ((600, 330, 720, 450), (670, 280, 830, 440), (780, 310, 910, 440), (620, 380, 900, 450)):
        draw.ellipse(box, fill=fill, outline=(*accent, 230), width=4)
    draw.polygon(((662, 392), (860, 392), (860, 445), (662, 445)), fill=fill)
    for x in (680, 760, 840):
        draw.line((x, 450, x, 540), fill=(*accent, 170), width=4)
        draw.ellipse((x - 22, 535, x + 22, 579), fill=(*accent, 220))
        draw.ellipse((x - 9, 548, x + 9, 566), fill=(14, 34, 54, 255))
    draw.line(_ellipse_points(760, 360, 70, 40, 0, 200, 340), fill=(225, 240, 250, 200), width=7)


def _draw_space_motif(draw, accent, headline):
    for x, y, r in ((520, 300, 3), (590, 560, 4), (940, 270, 3), (990, 520, 4), (880, 585, 3), (650, 262, 3)):
        draw.ellipse((x - r, y - r, x + r, y + r), fill=(230, 238, 255, 230))
    draw.ellipse((590, 300, 860, 570), fill=(42, 55, 125, 245), outline=(*accent, 230), width=5)
    draw.pieslice((590, 300, 860, 570), 100, 220, fill=(78, 96, 190, 255))
    draw.line(_ellipse_points(725, 435, 330, 90, -18), fill=(*accent, 160), width=4)
    draw.line(_ellipse_points(725, 435, 330, 90, -18, 200, 340), fill=(14, 28, 52, 255), width=4)
    sx, sy = 930, 330
    draw.polygon(((sx, sy - 28), (sx + 28, sy), (sx, sy + 28), (sx - 28, sy)), fill=(228, 236, 248, 255))
    draw.polygon(((sx - 36, sy - 8), (sx - 92, sy - 40), (sx - 74, sy + 2), (sx - 22, sy + 24)), fill=(*accent, 235))
    draw.polygon(((sx + 36, sy + 8), (sx + 92, sy + 40), (sx + 74, sy - 2), (sx + 22, sy - 24)), fill=(*accent, 235))


def _draw_energy_motif(draw, accent, headline):
    draw.line([(470, 540), (570, 490), (650, 510), (760, 430), (860, 450), (990, 330)],
              fill=(*BLUE, 150), width=5, joint="curve")
    draw.polygon(((760, 262), (842, 430), (678, 430)), fill=(*accent, 245))
    draw.ellipse((668, 355, 852, 545), fill=(*accent, 245))
    draw.arc((700, 390, 800, 510), 110, 190, fill=(255, 226, 170, 230), width=10)
    draw.ellipse((740, 470, 790, 520), fill=(*accent, 255))
    for x, y, r in ((560, 300, 18), (950, 520, 22), (980, 300, 12)):
        draw.ellipse((x - r, y - r, x + r, y + r), outline=(*accent, 150), width=4)


def _draw_gold_motif(draw, accent, headline):
    for cx, height in ((690, 5), (850, 3)):
        for i in range(height):
            y = 570 - i * 38
            draw.ellipse((cx - 110, y - 22, cx + 110, y + 40), fill=(150, 108, 30, 255))
            draw.ellipse((cx - 110, y - 40, cx + 110, y + 22), fill=(*accent, 255), outline=(255, 232, 160, 230), width=3)
            draw.ellipse((cx - 74, y - 28, cx + 74, y + 10), outline=(255, 238, 180, 190), width=3)
    draw.line([(470, 420), (550, 380), (610, 400), (700, 300)], fill=(*BLUE, 170), width=5, joint="curve")


def _draw_government_motif(draw, accent, headline):
    draw.pieslice((650, 270, 870, 490), 180, 360, fill=(*accent, 235), outline=(226, 238, 248, 230), width=4)
    draw.line((760, 272, 760, 238), fill=(226, 238, 248, 255), width=5)
    draw.polygon(((760, 238), (800, 250), (760, 262)), fill=(*RED, 240))
    draw.polygon(((644, 384), (876, 384), (890, 410), (630, 410)), fill=(226, 238, 248, 255))
    for x in (672, 716, 760, 804, 848):
        draw.line((x, 420, x, 540), fill=(226, 238, 248, 235), width=18)
    draw.polygon(((610, 548), (910, 548), (930, 580), (590, 580)), fill=(226, 238, 248, 255))
    for t in range(12):
        x, y = _ellipse_points(760, 430, 260, 190, 0, t * 30, t * 30, 1)[0]
        draw.ellipse((x - 7, y - 7, x + 7, y + 7), fill=(*accent, 190))


def _draw_conflict_motif(draw, accent, headline):
    cx, cy, r = 760, 430, 185
    _draw_globe(draw, cx, cy, r)
    _arrow(draw, (610, 540), (680, 330), (830, 330), (*accent, 245))
    _arrow(draw, (930, 560), (950, 450), (880, 400), (226, 238, 248, 220), 5)
    for x, y in ((830, 330), (640, 480)):
        draw.ellipse((x - 30, y - 30, x + 30, y + 30), outline=(*accent, 120), width=3)
        draw.ellipse((x - 10, y - 10, x + 10, y + 10), fill=(*accent, 255))


def _draw_globe(draw, cx, cy, r):
    draw.ellipse((cx - r, cy - r, cx + r, cy + r), fill=(18, 40, 64, 220), outline=(*BLUE, 190), width=4)
    for a in (60, 125):
        draw.ellipse((cx - a, cy - r, cx + a, cy + r), outline=(*BLUE, 110), width=2)
    for dy in (-100, -40, 40, 100):
        half = math.sqrt(r * r - dy * dy)
        draw.line((cx - half, cy + dy, cx + half, cy + dy), fill=(*BLUE, 100), width=2)


def _draw_world_motif(draw, accent, headline):
    _draw_globe(draw, 760, 430, 185)
    _arrow(draw, (580, 520), (700, 250), (900, 330), (*accent, 150), 4)
    for x, y in ((670, 360), (820, 300), (860, 490), (720, 520)):
        draw.ellipse((x - 21, y - 21, x + 21, y + 21), outline=(*RED, 110), width=3)
        draw.ellipse((x - 9, y - 9, x + 9, y + 9), fill=(*RED, 245))


TOPIC_MOTIFS = {
    "messaging": _draw_messaging_motif,
    "quantum": _draw_quantum_motif,
    "ai": _draw_ai_motif,
    "cloud": _draw_cloud_motif,
    "space": _draw_space_motif,
    "energy": _draw_energy_motif,
    "gold": _draw_gold_motif,
    "government": _draw_government_motif,
    "conflict": _draw_conflict_motif,
}


def _draw_abstract_background(
    image: Image.Image,
    category: int,
    accent: tuple[int, int, int],
    headline: str = "",
):
    gradient = Image.new("RGB", (1, 1080))
    for y in range(1080):
        blend = y / 1079
        color = tuple(int(start + (end - start) * blend) for start, end in zip(NAVY, (14, 31, 51)))
        gradient.putpixel((0, y), color)
    image.paste(gradient.resize((1080, 1080)), (0, 0))

    artwork = Image.new("RGBA", image.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(artwork, "RGBA")
    glow_x, glow_y = 540, 420
    for radius in range(245, 70, -25):
        alpha = max(3, 25 - (245 - radius) // 10)
        draw.ellipse(
            (glow_x - radius, glow_y - radius, glow_x + radius, glow_y + radius),
            outline=(*accent, alpha),
            width=18,
        )
    for x in range(0, 1080, 90):
        draw.line((x, ART_TOP, x, ART_BOTTOM), fill=(*BLUE, 20), width=1)
    for y in range(ART_TOP, ART_BOTTOM, 54):
        draw.line((0, y, 1080, y), fill=(*BLUE, 20), width=1)

    motif_layer = Image.new("RGBA", image.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(motif_layer, "RGBA")
    topic = None if (category == 2 and market_asset(headline)) else story_topic(headline)
    if topic:
        TOPIC_MOTIFS[topic](draw, TOPIC_ACCENTS[topic], headline)
    elif category == 1:
        _draw_cyber_motif(draw, accent, headline)
    elif category == 2 and market_asset(headline) == "bitcoin":
        _draw_bitcoin_motif(draw)
    elif category == 2 and market_asset(headline) == "ethereum":
        _draw_ethereum_motif(draw)
    elif category == 2 and market_asset(headline) == "crypto":
        _draw_crypto_network(draw, accent)
    elif category == 2:
        _draw_market_chart(draw, accent)
    else:
        _draw_world_motif(draw, accent, headline)

    mask = Image.new("L", image.size, 0)
    # Motifs are authored around x=760; shift them to the horizontal center of the card.
    artwork.alpha_composite(motif_layer, dest=(0, 0), source=(220, 0))
    mask.paste(255, (0, ART_TOP, 1080, ART_BOTTOM + 1))
    clipped_art = Image.composite(artwork, Image.new("RGBA", image.size, (0, 0, 0, 0)), mask)
    image.paste(Image.alpha_composite(image.convert("RGBA"), clipped_art).convert("RGB"))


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


_UNRENDERABLE = re.compile(
    "[\U0001F000-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF\uFE0F\u200D\u20E3\U000E0000-\U000E007F]"
)


def _printable_text(text: str) -> str:
    """Drop emoji and symbols the card fonts cannot draw (they render as boxes)."""
    return re.sub(r"\s+", " ", _UNRENDERABLE.sub("", text or "")).strip()


def _fit_text_layout(draw: ImageDraw.ImageDraw, headline: str, subtitle: str):
    headline = _printable_text(headline)
    subtitle = _printable_text(subtitle)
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

    draw.text((76, 55), "OSTRACE", font=_font(38), fill=(248, 250, 252, 255))
    draw.text((78, 108), "NEWS  /  INTELLIGENCE", font=_font(13), fill=(163, 187, 207, 255))

    label_font = _font(20)
    label_width = draw.textbbox((0, 0), visual_label, font=label_font)[2]
    marker_x = size - label_width - 91
    draw.ellipse((marker_x, 74, marker_x + 10, 84), fill=(*RED, 255))
    draw.text((size - label_width - 67, 68), visual_label, font=label_font, fill=(240, 244, 248, 255))
    draw.text((58, 170), LABELS.get(category, "NEWS"), font=_font(29), fill=(*accent, 255))
    draw.line((58, 223, 1000, 223), fill=(*accent, 180), width=6)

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

    draw.line((58, 1004, 1000, 1004), fill=(*accent, 190), width=4)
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
