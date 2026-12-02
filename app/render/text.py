"""Render text (including Hindi / Devanagari) into Pillow images.

Pillow can only shape Devanagari (conjuncts like क्ष, the ि matra moving before
its consonant, reph in र्म) when libraqm + fribidi are installed system-wide,
which is not portable across macOS / Windows / Linux. Instead we shape with
HarfBuzz (``uharfbuzz``) and rasterize glyphs with FreeType (``freetype-py``).
Both ship as pip wheels, so ``pip install`` is all any machine needs.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import freetype
import uharfbuzz as hb
from PIL import Image, ImageChops, ImageFilter

FONT_DIR = Path(__file__).resolve().parents[2] / "assets" / "fonts"
DEFAULT_FONT = FONT_DIR / "Poppins-ExtraBold.ttf"

# FreeType faces carry mutable size state, so rendering is serialized.
_lock = threading.Lock()


@dataclass(frozen=True)
class _Font:
    hb_font: hb.Font
    ft_face: freetype.Face


@lru_cache(maxsize=16)
def _load_font(path: str) -> _Font:
    blob = hb.Blob.from_file_path(path)
    return _Font(hb_font=hb.Font(hb.Face(blob)), ft_face=freetype.Face(path))


@dataclass
class TextImage:
    """A rendered line of text as a coverage mask (mode "L")."""

    mask: Image.Image
    baseline: int  # y of the baseline inside ``mask``
    advance: int  # horizontal pen advance in px (use for laying out words)
    left: int  # x offset of the pen origin inside ``mask`` (ink may overhang left)


def _is_devanagari(ch: str) -> bool:
    cp = ord(ch)
    return 0x0900 <= cp <= 0x097F or 0xA8E0 <= cp <= 0xA8FF or 0x1CD0 <= cp <= 0x1CFF


def script_runs(text: str) -> list[tuple[str, str]]:
    """Split a line into (script, text) runs: "Deva" for Hindi, "Latn" for everything else.

    HarfBuzz must shape each script separately. Shaping "Jimmy जिन्हें" as one buffer makes it
    guess Latin from the first letter and leaves the Hindi unshaped (ि in the wrong place,
    visible halants). Spaces, punctuation and joiners stay with the run they follow.
    """
    runs: list[list[str]] = []
    for ch in text:
        if _is_devanagari(ch):
            script = "Deva"
        elif ch.isalpha() or ch.isdigit():
            script = "Latn"
        else:  # space, punctuation, ZWJ/ZWNJ, emoji: neutral, joins the current run
            script = runs[-1][0] if runs else None
        if runs and (script is None or runs[-1][0] in (script, None)):
            if runs[-1][0] is None:
                runs[-1][0] = script
            runs[-1][1] += ch
        else:
            runs.append([script, ch])
    return [(s or "Latn", t) for s, t in runs]


def _shape(font: _Font, text: str, size: int):
    font.hb_font.scale = (size * 64, size * 64)  # 26.6 fixed point, matches FreeType
    infos, positions = [], []
    for script, run in script_runs(text):
        buf = hb.Buffer()
        buf.add_str(run)
        buf.direction = "ltr"
        buf.script = script
        buf.language = "hi" if script == "Deva" else "en"
        hb.shape(font.hb_font, buf, {"kern": True, "liga": True})
        infos += buf.glyph_infos
        positions += buf.glyph_positions
    return infos, positions


def render_line(text: str, size: int, font_path: str | Path = DEFAULT_FONT) -> TextImage:
    """Shape and rasterize one line of text at ``size`` px."""
    font = _load_font(str(font_path))
    with _lock:
        infos, positions = _shape(font, text, size)
        face = font.ft_face
        face.set_char_size(size * 64)

        glyphs = []  # (bitmap image, x, y) relative to pen origin at baseline
        pen_x = 0
        for info, pos in zip(infos, positions):
            face.load_glyph(info.codepoint, freetype.FT_LOAD_RENDER)
            slot = face.glyph
            bmp = slot.bitmap
            if bmp.width and bmp.rows:
                img = Image.frombytes("L", (bmp.width, bmp.rows), bytes(bmp.buffer), "raw", "L", bmp.pitch)
                x = (pen_x + pos.x_offset) / 64 + slot.bitmap_left
                y = -pos.y_offset / 64 - slot.bitmap_top
                glyphs.append((img, round(x), round(y)))
            pen_x += pos.x_advance

        ascender = face.size.ascender / 64
        descender = face.size.descender / 64  # negative

    advance = round(pen_x / 64)
    min_x = min([0] + [x for _, x, _ in glyphs])
    max_x = max([advance] + [x + g.width for g, x, _ in glyphs])
    min_y = min([round(-ascender)] + [y for _, _, y in glyphs])
    max_y = max([round(-descender)] + [y + g.height for g, _, y in glyphs])

    mask = Image.new("L", (max(1, max_x - min_x), max(1, max_y - min_y)), 0)
    for img, x, y in glyphs:
        layer = Image.new("L", mask.size, 0)
        layer.paste(img, (x - min_x, y - min_y))
        mask = ImageChops.lighter(mask, layer)  # overlapping matras must not cut each other
    return TextImage(mask=mask, baseline=-min_y, advance=advance, left=-min_x)


def shape_glyph_ids(text: str, font_path: str | Path = DEFAULT_FONT) -> list[int]:
    """Glyph ids HarfBuzz produces for ``text``, in visual order (used by health checks)."""
    font = _load_font(str(font_path))
    with _lock:
        infos, _ = _shape(font, text, 32)
    return [i.codepoint for i in infos]


def measure(text: str, size: int, font_path: str | Path = DEFAULT_FONT) -> int:
    """Horizontal advance of ``text`` in px (for line-wrapping and layout)."""
    font = _load_font(str(font_path))
    with _lock:
        _, positions = _shape(font, text, size)
    return round(sum(p.x_advance for p in positions) / 64)


def draw_text(
    canvas: Image.Image,
    xy: tuple[int, int],
    text: str,
    size: int,
    fill: str | tuple = "white",
    font_path: str | Path = DEFAULT_FONT,
    stroke_width: int = 0,
    stroke_fill: str | tuple = "black",
    anchor: str = "ls",
) -> TextImage:
    """Draw ``text`` on an RGBA ``canvas``.

    ``xy`` is the pen origin on the baseline when ``anchor="ls"`` (left, baseline),
    or the horizontal centre on the baseline when ``anchor="ms"``.
    """
    ti = render_line(text, size, font_path)
    x, y = xy
    if anchor == "ms":
        x -= ti.advance // 2
    elif anchor != "ls":
        raise ValueError(f"unsupported anchor {anchor!r}")
    ox, oy = x - ti.left, y - ti.baseline

    if stroke_width > 0:
        pad = stroke_width
        grown = Image.new("L", (ti.mask.width + 2 * pad, ti.mask.height + 2 * pad), 0)
        grown.paste(ti.mask, (pad, pad))
        grown = grown.filter(ImageFilter.MaxFilter(2 * stroke_width + 1))
        canvas.paste(Image.new("RGBA", grown.size, stroke_fill), (ox - pad, oy - pad), grown)
    canvas.paste(Image.new("RGBA", ti.mask.size, fill), (ox, oy), ti.mask)
    return ti
