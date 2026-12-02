"""Animated VOIDRUSH background: dark purple gradient with two slowly drifting glows.

Drawn at 1/4 resolution and upscaled, since the glows are soft anyway. That
keeps it to a few milliseconds per frame on a laptop CPU.
"""

from __future__ import annotations

import math

from PIL import Image

from app.brand import color

_SCALE = 4


def _radial_glow(diameter: int, rgba: tuple[int, int, int, int]) -> Image.Image:
    """Soft round glow whose alpha reaches exactly zero before the image edge (no visible box)."""
    # radial_gradient: 256×256, value = distance from centre (0 at centre, 255 at radius 128 and beyond)
    dist = Image.radial_gradient("L")
    peak = rgba[3]
    alpha = dist.point(lambda d: round(peak * max(0.0, 1 - d / 128) ** 2.2))
    glow = Image.new("RGBA", (256, 256), rgba[:3] + (0,))
    glow.putalpha(alpha)
    return glow.resize((diameter, diameter), Image.BICUBIC)


class Background:
    def __init__(self, size: tuple[int, int]):
        self.size = size
        w, h = size[0] // _SCALE, size[1] // _SCALE
        self.small = (w, h)

        top, bottom = color("bg_top"), color("bg_bottom")
        grad = Image.new("RGBA", (1, h))
        for y in range(h):
            p = y / max(1, h - 1)
            grad.putpixel((0, y), tuple(round(top[c] + (bottom[c] - top[c]) * p) for c in range(3)) + (255,))
        self.base = grad.resize((w, h))
        self.glow1 = _radial_glow(int(w * 1.6), color("glow_1", 150))
        self.glow2 = _radial_glow(int(w * 1.4), color("glow_2", 110))

    def frame(self, t: float) -> Image.Image:
        w, h = self.small
        img = self.base.copy()
        x1 = int(w * (0.15 + 0.12 * math.sin(t * 0.35)) - self.glow1.width / 2)
        y1 = int(h * (0.30 + 0.06 * math.cos(t * 0.27)) - self.glow1.height / 2)
        x2 = int(w * (0.85 + 0.10 * math.cos(t * 0.31)) - self.glow2.width / 2)
        y2 = int(h * (0.75 + 0.07 * math.sin(t * 0.23)) - self.glow2.height / 2)
        composite_at(img, self.glow1, x1, y1)
        composite_at(img, self.glow2, x2, y2)
        return img.convert("RGB").resize(self.size, Image.BILINEAR)


def composite_at(dst: Image.Image, src: Image.Image, x: int, y: int) -> None:
    """``dst.alpha_composite`` that accepts positions partly outside ``dst``."""
    sx, sy = max(0, -x), max(0, -y)
    dx, dy = max(0, x), max(0, y)
    w = min(src.width - sx, dst.width - dx)
    h = min(src.height - sy, dst.height - dy)
    if w > 0 and h > 0:
        dst.alpha_composite(src, (dx, dy), (sx, sy, sx + w, sy + h))
