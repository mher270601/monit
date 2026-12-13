import os
from dataclasses import dataclass, field
from pathlib import Path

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
    interval_minutes: int = 12
    max_items_per_cycle: int = 15
    story_ttl_hours: int = 48
    llm_model: str = "gemini-3.5-flash-lite"
    categories: dict = field(default_factory=dict)
    publish_to: list = field(default_factory=lambda: ["telegram"])
    rss: list = field(default_factory=list)
    telegram_channels: list = field(default_factory=list)

    def category_by_id(self, cid: int) -> Category | None:
        return next((c for c in self.categories.values() if c.id == cid), None)


def load_config(path: Path | None = None) -> Config:
    path = Path(os.environ.get("CONFIG_PATH", path or ROOT / "config.yaml"))
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    cats = {n: Category(name=n, **c) for n, c in raw.pop("categories").items()}
    # War news is never auto-published.
    for c in cats.values():
        if c.id == 3:
            c.manual_approval = True
    return Config(categories=cats, **raw)


def env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()
