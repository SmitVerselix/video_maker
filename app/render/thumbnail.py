"""Thumbnail: a photo from the video (or the brand backdrop), big bold text and the logo.

Shorts: 1080×1920 (9:16), uploadable in YouTube Studio on a computer. The text and
logo stay inside the central 4:5 area, because YouTube shows vertical thumbnails
cropped to 4:5 on the home and subscription feeds. Long videos: 1280×720 (16:9).
"""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageOps

from app.brand import color, font_path
from app.pipeline.captions import _round_dilate
from app.render.background import MotionBackdrop
from app.render.branding import on_light, wordmark
from app.render.graphics import fit_lines
from app.render.media_frames import brand_grade
from app.render.text import render_line

FONT = "Poppins-Black.ttf"


def _background(size: tuple[int, int], photo: Path | None, grade: bool, dim: bool = True) -> Image.Image:
    if photo is not None:
        try:
            with Image.open(photo) as im:
                img = ImageOps.fit(ImageOps.exif_transpose(im).convert("RGB"), size, Image.LANCZOS)
            if grade:
                img = brand_grade(img)
            if not dim:  # a drawing on white paper: keep it bright and clean
                return img
            img = Image.blend(img, Image.new("RGB", size), 0.3)
        except OSError:
            img = MotionBackdrop(size).frame(2.0)
    else:
        img = MotionBackdrop(size).frame(2.0)
    # vignette: darker edges pull the eye to the text
    w, h = size
    vignette = Image.radial_gradient("L").resize((w, h), Image.BILINEAR).point(lambda v: min(255, max(0, (v - 90) * 2)))
    return Image.composite(Image.new("RGB", size), img, vignette)


def _text_block(lines: list[str], size: int, fill: tuple, stroke: int) -> Image.Image:
    f = font_path(FONT)
    rendered = [render_line(line, size, f) for line in lines]
    line_h = round(size * 1.18)
    pad = stroke + 30
    width = max(r.advance for r in rendered) + 2 * pad
    height = line_h * (len(lines) - 1) + round(size * 1.4) + 2 * pad
    mask = Image.new("L", (width, height), 0)
    for i, r in enumerate(rendered):
        mask.paste(255, ((width - r.advance) // 2 - r.left, pad + round(size * 1.02) + i * line_h - r.baseline), r.mask)
    out = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    outline = _round_dilate(mask, stroke)
    out.paste(color("glow_1", 255), (0, 0), outline.filter(ImageFilter.GaussianBlur(stroke * 2)))
    out.paste((0, 0, 0, 255), (0, 0), outline)
    out.paste(fill, (0, 0), mask)
    return out


def _pill(text: str, size: int) -> Image.Image:
    lines, size = fit_lines(text, size, 60, 2, max_w=880, font=FONT)
    f = font_path(FONT)
    rendered = [render_line(line, size, f) for line in lines]
    line_h = round(size * 1.15)
    pad_x, pad_y = 44, 26
    w = max(r.advance for r in rendered) + 2 * pad_x
    h = line_h * (len(lines) - 1) + round(size * 1.3) + 2 * pad_y
    pill = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    ImageDraw.Draw(pill).rounded_rectangle((0, 0, w - 1, h - 1), radius=28, fill=color("highlight"))
    for i, r in enumerate(rendered):
        pill.paste(color("bg_top"), ((w - r.advance) // 2 - r.left, pad_y + round(size * 1.0) + i * line_h - r.baseline),
                   r.mask)
    glow = Image.new("RGBA", (w + 80, h + 80), (0, 0, 0, 0))
    g = Image.new("L", glow.size, 0)
    ImageDraw.Draw(g).rounded_rectangle((40, 40, 40 + w, 40 + h), radius=28, fill=220)
    glow.paste(color("glow_1", 255), (0, 0), g.filter(ImageFilter.GaussianBlur(26)))
    glow.paste(pill, (40, 40), pill)
    return glow.rotate(-2, resample=Image.BICUBIC, expand=True)  # slight tilt = energy


def make_thumbnail(
    out_dir: Path,
    top: str,
    highlight: str = "",
    photo: Path | None = None,
    grade: bool = True,
    size: tuple[int, int] = (1080, 1920),
    dim: bool = True,
) -> tuple[Path, Path]:
    """Write thumbnail.png and thumbnail.jpg into ``out_dir``; returns (png, jpg).
    ``dim``: darken the photo for contrast (off for stickman drawings on white)."""
    w, h = size
    landscape = w > h
    img = _background(size, photo, grade, dim)

    if landscape:  # 16:9 (1280×720): text is sized from the height
        logo = wordmark(round(h * 0.075))
        logo = logo if dim else on_light(wordmark(round(h * 0.075), glow=False))
        img.paste(logo, ((w - logo.width) // 2, round(h * 0.07)), logo)
        start, smallest, max_lines, center = round(h * 0.2), round(h * 0.1), 2, 0.55
    else:  # 9:16: keep everything inside the central 4:5 area the feeds show
        logo = wordmark(round(h * 0.045))
        logo = logo if dim else on_light(wordmark(round(h * 0.045), glow=False))
        img.paste(logo, ((w - logo.width) // 2, round(h * 0.2)), logo)
        start, smallest, max_lines, center = round(w * 0.17), round(w * 0.08), 3, 0.5

    lines, text_size = fit_lines(top or " ", start, smallest, max_lines, max_w=round(w * 0.88), font=FONT)
    block = _text_block(lines, text_size, color("text"), stroke=max(6, text_size // 14))
    pill = _pill(highlight, round(text_size * 0.75)) if highlight.strip() else None
    total_h = block.height + (pill.height - 40 if pill else 0)
    y = round(h * center - total_h / 2)
    img.paste(block, ((w - block.width) // 2, y), block)
    if pill:
        img.paste(pill, ((w - pill.width) // 2, y + block.height - 50), pill)

    out_dir.mkdir(parents=True, exist_ok=True)
    png, jpg = out_dir / "thumbnail.png", out_dir / "thumbnail.jpg"
    img.save(png, optimize=True)
    img.save(jpg, "JPEG", quality=92, optimize=True)
    return png, jpg
