"""VOIDRUSH brand theme (colours, caption style, video defaults) from assets/brand/theme.json."""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

from PIL import ImageColor

from app.config import ASSETS_DIR

THEME_FILE = ASSETS_DIR / "brand" / "theme.json"
FONT_DIR = ASSETS_DIR / "fonts"


@lru_cache(maxsize=1)
def theme() -> dict:
    return json.loads(THEME_FILE.read_text(encoding="utf-8"))


def color(name: str, alpha: int = 255) -> tuple[int, int, int, int]:
    r, g, b = ImageColor.getrgb(theme()["colors"][name])[:3]
    return (r, g, b, alpha)


def font_path(file_name: str) -> Path:
    return FONT_DIR / file_name
