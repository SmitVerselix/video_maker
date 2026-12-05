"""Icons from Google's Material Icons font (Apache 2.0), drawn like text, so no image files are needed."""

from __future__ import annotations

from functools import lru_cache

from PIL import Image, ImageFilter

from app.brand import color, font_path
from app.render.text import render_line

ICON_FONT = "MaterialIcons-Regular.ttf"
CODEPOINTS = "MaterialIcons-Regular.codepoints"

# Curated for the VOIDRUSH niche. Gemini picks from this list, so keep it short and meaningful.
ICONS = [
    "play_circle", "smart_display", "videocam", "live_tv", "sports_esports", "emoji_events", "trending_up",
    "bolt", "local_fire_department", "visibility", "groups", "public", "attach_money", "paid", "favorite",
    "thumb_up", "chat", "campaign", "mic", "headphones", "music_note", "photo_camera", "smartphone",
    "computer", "rocket_launch", "star", "diamond", "lock", "help", "psychology", "lightbulb", "timer",
    "history", "explore", "science", "auto_awesome", "workspace_premium", "military_tech", "celebration",
    "warning", "new_releases", "subscriptions", "movie", "person", "sports_soccer", "school", "savings",
    "handshake", "query_stats", "notifications_active",
    # everyday objects for stickman stories
    "alarm", "bed", "bedtime", "coffee", "home", "pets", "fastfood", "cake", "flight", "directions_car",
    "menu_book", "shopping_cart", "umbrella", "wb_sunny", "nightlight", "water_drop", "sports_basketball",
    "phone_in_talk", "card_giftcard", "key", "restaurant", "local_pizza", "icecream", "mood_bad", "pool",
    "beach_access", "park", "wifi", "battery_alert",
]


@lru_cache(maxsize=1)
def _codepoints() -> dict[str, str]:
    out = {}
    for line in font_path(CODEPOINTS).read_text(encoding="utf-8").splitlines():
        name, _, cp = line.partition(" ")
        if cp:
            out[name] = chr(int(cp, 16))
    return out


def available_icons() -> list[str]:
    cps = _codepoints()
    return [n for n in ICONS if n in cps]


def valid_icon(name: str | None, default: str = "auto_awesome") -> str:
    name = (name or "").strip().lower()
    return name if name in _codepoints() and name in ICONS else default


@lru_cache(maxsize=64)
def render_icon(name: str, size: int, glow: bool = True) -> Image.Image:
    """The icon in the highlight colour with a soft purple glow, as RGBA."""
    char = _codepoints()[valid_icon(name)]
    ti = render_line(char, size, font_path(ICON_FONT))
    pad = size // 4
    mask = Image.new("L", (ti.mask.width + 2 * pad, ti.mask.height + 2 * pad), 0)
    mask.paste(ti.mask, (pad, pad))
    out = Image.new("RGBA", mask.size, (0, 0, 0, 0))
    if glow:
        out.paste(color("glow_1", 255), (0, 0), mask.filter(ImageFilter.GaussianBlur(size / 8)))
    out.paste(color("highlight"), (0, 0), mask)
    return out
