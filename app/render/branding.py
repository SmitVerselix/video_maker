"""VOIDRUSH branding: wordmark, corner watermark, progress bar, intro sting and outro call to action.

The wordmark is drawn in code ("VOID" white, "RUSH" purple). To use a real logo,
put a transparent PNG at assets/brand/logo.png: it replaces the wordmark everywhere.
"""

from __future__ import annotations

from functools import lru_cache

from PIL import Image, ImageDraw, ImageFilter, ImageOps, ImageStat

from app.brand import color, font_path, theme
from app.config import ASSETS_DIR
from app.render.background import MotionBackdrop
from app.render.graphics import ease_back, ease_out, faded, paste_center, text_image
from app.render.icons import render_icon
from app.render.text import render_line

LOGO_FILE = ASSETS_DIR / "brand" / "logo.png"
WORDMARK_FONT = "Poppins-Black.ttf"


def _brand() -> dict:
    return theme().get("branding", {})


@lru_cache(maxsize=8)
def wordmark(height: int, glow: bool = True) -> Image.Image:
    """The channel logo as RGBA, ``height`` px tall (user's logo.png if present)."""
    if LOGO_FILE.exists():
        with Image.open(LOGO_FILE) as im:
            im = ImageOps.exif_transpose(im).convert("RGBA")
        return im.resize((max(1, round(im.width * height / im.height)), height), Image.LANCZOS)

    name = theme().get("channel_name", "VOIDRUSH").upper()
    split = len(name) // 2 if name != "VOIDRUSH" else 4
    first, second = name[:split], name[split:]
    size = round(height * 0.78)
    f = font_path(WORDMARK_FONT)
    a, b = render_line(first, size, f), render_line(second, size, f)
    gap = round(size * 0.02)
    pad = round(size * 0.35)
    w = a.advance + gap + b.advance + 2 * pad
    h = max(a.mask.height, b.mask.height) + 2 * pad
    baseline = pad + max(a.baseline, b.baseline)
    mask_a, mask_b = Image.new("L", (w, h), 0), Image.new("L", (w, h), 0)
    mask_a.paste(a.mask, (pad - a.left, baseline - a.baseline))
    mask_b.paste(b.mask, (pad + a.advance + gap - b.left, baseline - b.baseline))
    out = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    if glow:
        both = Image.new("L", (w, h), 0)
        both.paste(255, (0, 0), mask_a)
        both.paste(255, (0, 0), mask_b)
        out.paste(color("glow_1", 255), (0, 0), both.filter(ImageFilter.GaussianBlur(size / 7)))
    out.paste(color("text"), (0, 0), mask_a)
    out.paste(color("highlight"), (0, 0), mask_b)
    return out.crop(out.getbbox())


class Watermark:
    """Small, semi-transparent logo in a corner for the whole video (clear of the Shorts UI)."""

    def __init__(self, size: tuple[int, int]):
        cfg = _brand()
        self.img = faded(wordmark(cfg.get("watermark_height", 44), glow=False), cfg.get("watermark_opacity", 0.75))
        self.dark = on_light(self.img)
        landscape = size[0] > size[1]
        self.pos = (cfg.get("watermark_x", 48), 44 if landscape else cfg.get("watermark_y", 96))
        self.box = (*self.pos, self.pos[0] + self.img.width, self.pos[1] + self.img.height)

    def draw(self, frame: Image.Image) -> None:
        # Over a bright background (stickman paper, a sunny photo) the white part of the logo would vanish.
        bright = ImageStat.Stat(frame.crop(self.box).convert("L")).mean[0] > 170
        img = self.dark if bright else self.img
        frame.paste(img, self.pos, img)


def on_light(logo: Image.Image) -> Image.Image:
    """The logo for bright backgrounds: its white/light parts become near-black, colours stay."""
    r, g, b, a = logo.split()
    light = Image.merge("RGB", (r, g, b)).convert("L").point(lambda v: 255 if v > 200 else 0)
    out = logo.copy()
    out.paste((24, 24, 24, 255), (0, 0), Image.composite(a, Image.new("L", logo.size, 0), light))
    return out


class ProgressBar:
    """A thin purple bar along the top that fills as the video plays (helps viewers stay to the end)."""

    def __init__(self, size: tuple[int, int], total: float):
        self.w = size[0]
        self.total = max(total, 0.1)
        self.h = _brand().get("progress_height", 10)
        self.track = Image.new("RGBA", (self.w, self.h), (255, 255, 255, 40))
        self.fill_rgb = color("highlight")[:3]

    def draw(self, frame: Image.Image, t: float) -> None:
        frame.paste(self.track, (0, 0), self.track)
        x = round(self.w * min(max(t / self.total, 0.0), 1.0))
        if x > 0:
            ImageDraw.Draw(frame).rectangle((0, 0, x, self.h - 1), fill=self.fill_rgb)
            ImageDraw.Draw(frame).rectangle((max(0, x - 6), 0, x, self.h - 1), fill=(255, 255, 255))


class IntroSting:
    """~1 s logo slam: flash, wordmark punches in, tagline fades up."""

    def __init__(self, size: tuple[int, int], backdrop: MotionBackdrop, duration: float):
        self.size, self.backdrop, self.duration = size, backdrop, duration
        self.logo = wordmark(170)
        tagline = theme().get("tagline", "").upper()
        self.tagline = text_image([tagline], 44, font="Poppins-Bold.ttf", fill="text", glow=False) if tagline else None
        self.white = Image.new("RGB", size, (255, 255, 255))

    def frame(self, t: float) -> Image.Image:
        frame = self.backdrop.frame(t)
        cx, cy = self.size[0] / 2, self.size[1] * 0.45
        scale = 1.45 - 0.45 * ease_back(t / 0.28)
        paste_center(frame, self.logo, cx, cy, scale=scale, alpha=ease_out(t / 0.12))
        if self.tagline:
            p = ease_out((t - 0.35) / 0.3)
            paste_center(frame, self.tagline, cx, cy + 150 + 20 * (1 - p), alpha=p)
        flash = max(0.0, 1 - t / 0.16) * 0.7
        if flash > 0:
            frame = Image.blend(frame, self.white, flash)
        out_p = (t - (self.duration - 0.15)) / 0.15  # quick dip to black into the first scene
        if out_p > 0:
            frame = Image.blend(frame, Image.new("RGB", self.size), min(out_p, 1.0) * 0.85)
        return frame


class OutroCTA:
    """~2 s end card: logo, a FOLLOW button with a bell that gets 'tapped', and the tagline."""

    def __init__(self, size: tuple[int, int], backdrop: MotionBackdrop, duration: float):
        self.size, self.backdrop, self.duration = size, backdrop, duration
        self.logo = wordmark(130)
        label = _brand().get("cta_button", "FOLLOW")
        text = render_line(label, 64, font_path(WORDMARK_FONT))
        bell = render_icon("notifications_active", 64, glow=False)
        bw, bh = text.advance + 200, 130
        button = Image.new("RGBA", (bw, bh), (0, 0, 0, 0))
        ImageDraw.Draw(button).rounded_rectangle((0, 0, bw - 1, bh - 1), radius=bh // 2, fill=color("highlight"))
        bell_white = Image.new("RGBA", bell.size, (255, 255, 255, 0))
        bell_white.putalpha(bell.getchannel("A"))
        button.paste(bell_white, (44, (bh - bell.height) // 2), bell_white)
        button.paste(color("bg_top"), (44 + bell.width + 10 - text.left, bh // 2 + 22 - text.baseline), text.mask)
        glow = Image.new("RGBA", (bw + 80, bh + 80), (0, 0, 0, 0))
        g = Image.new("L", glow.size, 0)
        ImageDraw.Draw(g).rounded_rectangle((40, 40, 40 + bw, 40 + bh), radius=bh // 2, fill=200)
        glow.paste(color("glow_1", 255), (0, 0), g.filter(ImageFilter.GaussianBlur(24)))
        glow.paste(button, (40, 40), button)
        self.button = glow
        self.subtitle = text_image([theme().get("tagline", "")], 46, font="Poppins-Bold.ttf", glow=False)

    def frame(self, t: float) -> Image.Image:
        frame = self.backdrop.frame(t + 10.0)
        cx, h = self.size[0] / 2, self.size[1]
        landscape = self.size[0] > h
        logo_y, button_y, sub_y = (0.30, 0.52, 0.68) if landscape else (0.333, 0.469, 0.5625)
        p = ease_out(t / 0.3)
        paste_center(frame, self.logo, cx, h * logo_y + 40 * (1 - p), alpha=p)
        tap = 1.0 - 0.08 * max(0.0, 1 - abs(t - 1.1) / 0.12)  # a quick "press" at 1.1 s
        paste_center(frame, self.button, cx, h * button_y, scale=max(0.01, ease_back((t - 0.25) / 0.35)) * tap)
        paste_center(frame, self.subtitle, cx, h * sub_y, alpha=ease_out((t - 0.5) / 0.3))
        return frame
