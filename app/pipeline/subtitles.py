"""Long-form subtitles: classic 1–2 line cues at the bottom of a 16:9 frame, plus an .srt file.

Cues break at sentence ends, long pauses, a maximum duration, or when the text
would need more than two lines. Each cue is rendered once and cached.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

from app.brand import font_path, theme
from app.pipeline.align import CaptionWord
from app.render.text import measure, render_line

_PAUSE = 0.6  # a silence this long ends a cue
_HOLD = 0.5  # keep a cue on screen this long after its last word (unless the next one starts)
_MIN_SECONDS = 0.8


@dataclass
class Cue:
    start: float
    end: float
    lines: list[str]


def _cfg() -> dict:
    return theme().get("subtitles", {})


def _width(text: str) -> int:
    cfg = _cfg()
    return measure(text, cfg.get("size", 54), font_path(cfg.get("font", "Poppins-Bold.ttf")))


def _wrap(words: list[str], max_px: int) -> list[str]:
    """One line if it fits, else the most balanced two-line split."""
    text = " ".join(words)
    if len(words) == 1 or _width(text) <= max_px:
        return [text]
    best = min(range(1, len(words)),
               key=lambda k: max(_width(" ".join(words[:k])), _width(" ".join(words[k:]))))
    return [" ".join(words[:best]), " ".join(words[best:])]


def group_subtitles(words: list[CaptionWord], frame_width: int) -> list[Cue]:
    cfg = _cfg()
    max_px = round(frame_width * 0.72)
    capacity = max_px * cfg.get("max_lines", 2) * 0.92
    max_seconds = cfg.get("max_seconds", 6.0)
    space = _width(" ")

    chunks: list[list[CaptionWord]] = []
    cur: list[CaptionWord] = []
    used = 0
    for i, w in enumerate(words):
        wpx = _width(w.text)
        if cur and (used + space + wpx > capacity or w.end - cur[0].start > max_seconds):
            chunks.append(cur)
            cur, used = [], 0
        cur.append(w)
        used += (space if used else 0) + wpx
        nxt = words[i + 1] if i + 1 < len(words) else None
        pause = nxt is not None and nxt.start - w.end >= _PAUSE
        if (w.sentence_end and w.end - cur[0].start >= 1.0) or pause:
            chunks.append(cur)
            cur, used = [], 0
    if cur:
        chunks.append(cur)

    cues = []
    for i, ch in enumerate(chunks):
        start = ch[0].start
        end = ch[-1].end + _HOLD
        if i + 1 < len(chunks):
            end = min(end, chunks[i + 1][0].start)
        end = max(end, start + _MIN_SECONDS)
        if i + 1 < len(chunks):
            end = min(end, chunks[i + 1][0].start)
        cues.append(Cue(start, end, _wrap([w.text for w in ch], max_px)))
    return cues


def _timestamp(t: float) -> str:
    ms = max(0, round(t * 1000))
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def to_srt(cues: list[Cue], offset: float = 0.0) -> str:
    """SubRip text; ``offset`` shifts every cue (e.g. by the intro length)."""
    blocks = [f"{i}\n{_timestamp(c.start + offset)} --> {_timestamp(c.end + offset)}\n" + "\n".join(c.lines)
              for i, c in enumerate(cues, 1)]
    return "\n\n".join(blocks) + "\n"


def write_srt(path: Path, cues: list[Cue], offset: float = 0.0) -> Path:
    path.write_text(to_srt(cues, offset), encoding="utf-8")
    return path


class SubtitleRenderer:
    """Draws the cue for time ``t`` near the bottom of the frame on a translucent dark box."""

    def __init__(self, cues: list[Cue], frame_size: tuple[int, int]):
        self.cues = cues
        self.w, self.h = frame_size
        self._i = 0

    def cue_at(self, t: float) -> int | None:
        if self._i >= len(self.cues) or (self._i > 0 and self.cues[self._i - 1].start > t):
            self._i = 0
        while self._i < len(self.cues) and self.cues[self._i].end <= t:
            self._i += 1
        if self._i < len(self.cues) and self.cues[self._i].start <= t:
            return self._i
        return None

    def draw(self, frame: Image.Image, t: float) -> None:
        i = self.cue_at(t)
        if i is None:
            return
        img = self._render(i)
        x = (self.w - img.width) // 2
        y = self.h - _cfg().get("bottom_margin", 70) - img.height
        frame.paste(img, (x, y), img)

    @lru_cache(maxsize=256)  # noqa: B019 - one renderer per video
    def _render(self, index: int) -> Image.Image:
        cfg = _cfg()
        size = cfg.get("size", 54)
        f = font_path(cfg.get("font", "Poppins-Bold.ttf"))
        rendered = [render_line(line, size, f) for line in self.cues[index].lines]
        line_h = round(size * 1.35)
        pad_x, pad_y = 28, 14
        width = max(r.advance for r in rendered) + 2 * pad_x
        height = line_h * len(rendered) + 2 * pad_y
        out = Image.new("RGBA", (width, height), (0, 0, 0, 0))
        ImageDraw.Draw(out).rounded_rectangle((0, 0, width - 1, height - 1), radius=14,
                                              fill=(0, 0, 0, round(255 * cfg.get("box_opacity", 0.6))))
        mask = Image.new("L", out.size, 0)
        for li, r in enumerate(rendered):
            x = (width - r.advance) // 2
            baseline = pad_y + round(size * 1.08) + li * line_h
            mask.paste(255, (x - r.left, baseline - r.baseline), r.mask)
        out.paste((0, 0, 0, 255), (2, 3), mask.filter(ImageFilter.GaussianBlur(2)))  # soft shadow
        out.paste((255, 255, 255, 255), (0, 0), mask)
        return out
