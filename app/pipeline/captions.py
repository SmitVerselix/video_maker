"""Word-by-word highlight captions for Shorts.

Words are grouped 1–N at a time (breaking at punctuation and pauses). While a
group is on screen, the word being spoken is drawn in the highlight colour.
Each (group, active word) image is rendered once and cached, so per-frame cost
is just a paste.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from functools import lru_cache

from PIL import Image, ImageFilter

from app.brand import color, font_path, theme
from app.pipeline.align import CaptionWord
from app.render.text import measure, render_line

_PAUSE_BREAK = 0.35  # a silence this long (s) ends a caption group
_HIDE_AFTER = 0.6  # hide captions if the next group starts this much later (s)
_HOLD = 0.25  # keep the last group visible this long after its last word (s)


@dataclass
class CaptionGroup:
    words: list[CaptionWord]
    start: float
    end: float
    lines: list[list[int]] = field(default_factory=list)  # word indexes per line


def group_words(words: list[CaptionWord], max_words: int | None = None) -> list[CaptionGroup]:
    cfg = theme()["captions"]
    max_words = max_words or cfg["max_words"]
    groups: list[list[CaptionWord]] = []
    current: list[CaptionWord] = []
    for i, w in enumerate(words):
        if current and not _fits([x.text for x in current] + [w.text], cfg):
            groups.append(current)  # long (e.g. English) words: never wider than two caption lines
            current = []
        current.append(w)
        nxt = words[i + 1] if i + 1 < len(words) else None
        pause = nxt is not None and nxt.start - w.end >= _PAUSE_BREAK
        width = _line_width([x.text for x in current], cfg)
        if w.break_after or pause or len(current) >= max_words or nxt is None or width > cfg["max_width"] * 1.6:
            groups.append(current)
            current = []

    out: list[CaptionGroup] = []
    for gi, ws in enumerate(groups):
        nxt_start = groups[gi + 1][0].start if gi + 1 < len(groups) else None
        end = ws[-1].end + _HOLD
        if nxt_start is not None and nxt_start - ws[-1].end < _HIDE_AFTER:
            end = nxt_start  # stay on screen until the next group takes over
        out.append(CaptionGroup(words=ws, start=ws[0].start, end=max(end, ws[0].start + 0.05)))
    for g in out:
        g.lines = _wrap([w.text for w in g.words], cfg)
    return out


def _line_width(texts: list[str], cfg: dict) -> int:
    f = font_path(cfg["font"])
    space = measure(" ", cfg["size"], f)
    return sum(measure(t, cfg["size"], f) for t in texts) + space * (len(texts) - 1)


def _fits(texts: list[str], cfg: dict) -> bool:
    """Whether these words fit on at most two lines of max_width."""
    return all(_line_width([texts[i] for i in line], cfg) <= cfg["max_width"] for line in _wrap(texts, cfg))


def _wrap(texts: list[str], cfg: dict) -> list[list[int]]:
    """One line if it fits, else the most balanced two-line split."""
    idx = list(range(len(texts)))
    if len(texts) == 1 or _line_width(texts, cfg) <= cfg["max_width"]:
        return [idx]
    best = min(
        range(1, len(texts)),
        key=lambda k: max(_line_width(texts[:k], cfg), _line_width(texts[k:], cfg)),
    )
    return [idx[:best], idx[best:]]


def _round_dilate(mask: Image.Image, radius: int) -> Image.Image:
    """Grow ``mask`` by about ``radius`` px with rounded corners (a square MaxFilter looks boxy).

    A Gaussian blur spreads ink outward evenly in every direction; thresholding at a
    low level turns that spread into a smooth, anti-aliased outline.
    """
    half = mask.filter(ImageFilter.MaxFilter(2 * (radius // 2) + 1))  # cheap first half of the growth
    blurred = half.filter(ImageFilter.GaussianBlur(radius / 2.2))
    return blurred.point(lambda v: 0 if v < 4 else min(255, (v - 4) * 20))


class CaptionRenderer:
    """Draws the caption for time ``t`` onto a frame."""

    def __init__(self, groups: list[CaptionGroup], frame_size: tuple[int, int]):
        self.groups = groups
        self.frame_w, self.frame_h = frame_size
        self.cfg = theme()["captions"]
        self._font = font_path(self.cfg["font"])
        self._gi = 0  # frames are requested in time order; remember where we are

    def group_at(self, t: float) -> CaptionGroup | None:
        if self._gi >= len(self.groups) or (self._gi > 0 and self.groups[self._gi - 1].start > t):
            self._gi = 0
        while self._gi < len(self.groups) and self.groups[self._gi].end <= t:
            self._gi += 1
        if self._gi < len(self.groups) and self.groups[self._gi].start <= t:
            return self.groups[self._gi]
        return None

    def draw(self, frame: Image.Image, t: float) -> None:
        g = self.group_at(t)
        if g is None:
            return
        active = 0
        for i, w in enumerate(g.words):
            if w.start <= t:
                active = i
        img = self._render(self._gi, active)

        age = t - g.start
        pop = self.cfg["pop_in_seconds"]
        if age < pop:  # ease-out scale 0.85 → 1.0
            p = age / pop
            s = 0.85 + 0.15 * (1 - (1 - p) ** 3)
            img = img.resize((max(1, round(img.width * s)), max(1, round(img.height * s))), Image.BILINEAR)

        if img.width > self.frame_w * 0.96:  # a single very long word
            k = self.frame_w * 0.96 / img.width
            img = img.resize((round(img.width * k), round(img.height * k)), Image.BILINEAR)
        x = (self.frame_w - img.width) // 2
        y = self.cfg["center_y"] - img.height // 2
        frame.paste(img, (x, y), img)

    @lru_cache(maxsize=4096)  # noqa: B019 - one renderer per video, bounded cache
    def _render(self, group_index: int, active: int) -> Image.Image:
        g = self.groups[group_index]
        size, stroke = self.cfg["size"], self.cfg["stroke_width"]
        space = measure(" ", size, self._font)
        line_h = round(size * (1.25 + self.cfg["line_gap"]))
        pad = stroke + 24  # room for stroke + shadow

        rendered = {i: render_line(g.words[i].text, size, self._font) for i in range(len(g.words))}
        line_widths = [sum(rendered[i].advance for i in line) + space * (len(line) - 1) for line in g.lines]
        width = max(line_widths) + 2 * pad
        height = line_h * len(g.lines) + 2 * pad
        text_mask = Image.new("L", (width, height), 0)
        highlight_mask = Image.new("L", (width, height), 0)

        baseline0 = pad + round(size * 1.05)
        for li, line in enumerate(g.lines):
            x = pad + (width - 2 * pad - line_widths[li]) // 2
            baseline = baseline0 + li * line_h
            for i in line:
                ti = rendered[i]
                target = highlight_mask if i == active else text_mask
                target.paste(255, (x - ti.left, baseline - ti.baseline), ti.mask)
                x += ti.advance + space

        ink = Image.new("L", (width, height), 0)
        ink.paste(255, (0, 0), text_mask)
        ink.paste(255, (0, 0), highlight_mask)
        stroke_mask = _round_dilate(ink, stroke) if stroke else ink

        out = Image.new("RGBA", (width, height), (0, 0, 0, 0))
        if self.cfg.get("shadow"):
            shadow = stroke_mask.filter(ImageFilter.GaussianBlur(10)).point(lambda v: v * 0.6)
            out.paste((0, 0, 0, 255), (0, 8), shadow)
        out.paste(color("stroke"), (0, 0), stroke_mask)
        out.paste(color("text"), (0, 0), text_mask)
        out.paste(color("highlight"), (0, 0), highlight_mask)
        return out
