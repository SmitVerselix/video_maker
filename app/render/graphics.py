"""Graphic card scenes: a big headline on the animated VOIDRUSH background.

Used for numbers, questions and quiz clues, and as the always-works fallback
when stock and AI images are unavailable. The headline sits in the upper half
so it never collides with the captions.
"""

from __future__ import annotations

import math

from PIL import Image, ImageDraw, ImageFilter

from app.brand import color, font_path
from app.render.background import Background
from app.render.text import measure, render_line

FONT = "Poppins-Black.ttf"
MAX_WIDTH = 900
TOP_CENTER_Y = 640


def _fit(words: list[str], size: int) -> list[str]:
    """Greedy wrap into lines no wider than MAX_WIDTH."""
    f = font_path(FONT)
    lines, cur = [], ""
    for w in words:
        trial = f"{cur} {w}".strip()
        if cur and measure(trial, size, f) > MAX_WIDTH:
            lines.append(cur)
            cur = w
        else:
            cur = trial
    if cur:
        lines.append(cur)
    return lines


def render_headline(text: str) -> Image.Image:
    """Headline in white with a purple glow and a purple underline bar."""
    words = text.split() or ["VOIDRUSH"]
    f = font_path(FONT)
    size = 150
    lines = _fit(words, size)
    while size > 70 and (len(lines) > 3 or any(measure(line, size, f) > MAX_WIDTH for line in lines)):
        size -= 10
        lines = _fit(words, size)

    rendered = [render_line(line, size, f) for line in lines]
    line_h = round(size * 1.3)
    pad = 60
    width = max(r.advance for r in rendered) + 2 * pad
    height = line_h * len(lines) + 2 * pad + 40
    mask = Image.new("L", (width, height), 0)
    for i, r in enumerate(rendered):
        x = (width - r.advance) // 2
        baseline = pad + round(size * 1.05) + i * line_h
        mask.paste(255, (x - r.left, baseline - r.baseline), r.mask)

    out = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    glow = mask.filter(ImageFilter.GaussianBlur(22))
    out.paste(color("glow_1", 255), (0, 0), glow)
    out.paste(color("text"), (0, 0), mask)
    bar_w = min(width - 2 * pad, 360)
    bar_y = height - pad // 2 - 14
    ImageDraw.Draw(out).rounded_rectangle(((width - bar_w) // 2, bar_y, (width + bar_w) // 2, bar_y + 14),
                                          radius=7, fill=color("highlight"))
    return out


class GraphicCard:
    def __init__(self, headline: str, size: tuple[int, int], background: Background):
        self.size = size
        self.bg = background
        self.headline = render_headline(headline)

    def frame(self, t: float) -> Image.Image:
        frame = self.bg.frame(t + 3.0)
        img = self.headline
        if t < 0.25:  # pop in
            p = t / 0.25
            s = 0.7 + 0.3 * (1 - (1 - p) ** 3)
            img = img.resize((max(1, round(img.width * s)), max(1, round(img.height * s))), Image.BILINEAR)
        bob = round(6 * math.sin(t * 2.0))
        x = (self.size[0] - img.width) // 2
        y = TOP_CENTER_Y - img.height // 2 + bob
        frame.paste(img, (x, y), img)
        return frame

    def close(self) -> None:
        pass
