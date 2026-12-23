import os
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import yaml
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

DATA_DIR = Path(os.environ.get("DATA_DIR", ROOT / "data"))
IMAGE_DIR = DATA_DIR / "images"


@dataclass
class Category:
    name: str
    id: int
    tone: str
    min_sources: int
    min_confidence: float
    manual_approval: bool = True
    disclaimer: str = ""


@dataclass
class Config:
    interval_minutes: int = 30
    max_items_per_cycle: int = 4
    max_llm_requests_per_day: int = 400
    story_ttl_hours: int = 24
    llm_model: str = "gemini-3.5-flash-lite"
    visual_generation_model: str = "gemini-nano-banana-3"
    categories: dict = field(default_factory=dict)
    publish_to: list = field(default_factory=lambda: ["telegram"])
    rss: list = field(default_factory=list)
    telegram_channels: list = field(default_factory=list)
    schedule_timezone: str = "Asia/Yerevan"
    publishing_slots: list[str] = field(default_factory=lambda: ["09:00", "12:00", "15:00", "18:00", "21:00"])

    def category_by_id(self, cid: int) -> Category | None:
        return next((c for c in self.categories.values() if c.id == cid), None)


def load_config(path: Path | None = None) -> Config:
    path = Path(os.environ.get("CONFIG_PATH", path or ROOT / "config.yaml"))
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    cats = {n: Category(name=n, **c) for n, c in raw.pop("categories").items()}
    cfg = Config(categories=cats, **raw)
    if cfg.max_llm_requests_per_day < 1:
        raise ValueError("max_llm_requests_per_day must be positive")
    try:
        ZoneInfo(cfg.schedule_timezone)
    except ZoneInfoNotFoundError as e:
        raise ValueError(f"Unknown scheduling timezone: {cfg.schedule_timezone}") from e
    for slot in cfg.publishing_slots:
        try:
            datetime.strptime(slot, "%H:%M")
        except ValueError as e:
            raise ValueError(f"Invalid publishing slot {slot!r}; expected HH:MM") from e
    # War news is never auto-published.
    for c in cats.values():
        if c.id == 3:
            c.manual_approval = True
    return cfg


def env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()
