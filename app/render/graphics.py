"""Motion-graphic scenes: original, offline, unlimited, with no copyright risk.

Templates (Gemini picks one per scene, or the offline planner does):
    headline  icon + key phrase
    stat      big number that counts up + label
    question  giant faint "?" behind the question
    list      title + up to 4 items revealed one by one
    versus    two sides with a glowing VS badge
    timeline  a line drawing across up to 4 steps ("2012: Gaming")
    kinetic   words slamming in one at a time

Everything is drawn in the upper part of the frame (y ≈ 200–1000 on 1080×1920),
leaving the caption area free. Static parts are rendered once; frames only paste
and lightly transform them.
"""

from __future__ import annotations

import math
import re
from dataclasses import asdict, dataclass, field

from PIL import Image, ImageDraw, ImageFilter

from app.brand import color, font_path
from app.render.background import MotionBackdrop
from app.render.icons import render_icon, valid_icon
from app.render.text import measure, render_line

TEMPLATES = ("headline", "stat", "question", "list", "versus", "timeline", "kinetic")
BOLD = "Poppins-Black.ttf"
SEMI = "Poppins-ExtraBold.ttf"
MAX_W = 900


@dataclass
class GraphicSpec:
    template: str = "headline"
    headline: str = ""
    number: str = ""
    label: str = ""
    items: list[str] = field(default_factory=list)
    left: str = ""
    right: str = ""
    icon: str = ""

    def to_dict(self) -> dict:
        return asdict(self)

    def __post_init__(self) -> None:
        self.items = [str(i).strip() for i in (self.items or []) if str(i).strip()][:4]
        for f in ("headline", "number", "label", "left", "right", "icon"):
            setattr(self, f, str(getattr(self, f) or "").strip())
        if self.template not in TEMPLATES:
            self.template = "headline"
        self.normalized()

    @classmethod
    def from_dict(cls, d: dict | None) -> GraphicSpec:
        d = d or {}
        return cls(**{k: d[k] for k in cls.__dataclass_fields__ if k in d and d[k] is not None})

    def normalized(self) -> GraphicSpec:
        """Downgrade templates that lack the fields they need, so a card is never empty."""
        t = self.template
        if t == "stat" and not re.search(r"\d", self.number):
            t = "headline"
        elif t == "list" and len(self.items) < 2:
            t = "headline"
        elif t == "versus" and not (self.left and self.right):
            t = "headline"
        elif t == "timeline" and len(self.items) < 2:
            t = "headline"
        self.template = t
        if not self.headline:
            self.headline = self.label or self.number or "VOIDRUSH"
        return self


# ---------- helpers ----------

def ease_out(p: float) -> float:
    p = min(max(p, 0.0), 1.0)
    return 1 - (1 - p) ** 3


def ease_back(p: float) -> float:
    p = min(max(p, 0.0), 1.0)
    c = 1.70158
    return 1 + (c + 1) * (p - 1) ** 3 + c * (p - 1) ** 2


def fit_lines(text: str, size: int, min_size: int, max_lines: int, max_w: int = MAX_W, font: str = BOLD):
    """Wrap ``text`` into at most ``max_lines`` lines of ``max_w`` px, shrinking the font if needed."""
    f = font_path(font)
    words = text.split() or [" "]
    while True:
        lines, cur = [], ""
        for w in words:
            trial = f"{cur} {w}".strip()
            if cur and measure(trial, size, f) > max_w:
                lines.append(cur)
                cur = w
            else:
                cur = trial
        lines.append(cur)
        fits = len(lines) <= max_lines and all(measure(line, size, f) <= max_w for line in lines)
        if fits or size <= min_size:
            return lines[:max_lines], size
        size -= 6


def text_image(lines: list[str], size: int, font: str = BOLD, fill: str = "text", glow: bool = True,
               line_gap: float = 1.22) -> Image.Image:
    """Centered multi-line text as RGBA, white (or ``fill``) with an optional purple glow."""
    f = font_path(font)
    rendered = [render_line(line, size, f) for line in lines]
    pad = max(20, size // 3)
    line_h = round(size * line_gap)
    width = max(r.advance for r in rendered) + 2 * pad
    height = line_h * (len(lines) - 1) + round(size * 1.45) + 2 * pad
    mask = Image.new("L", (width, height), 0)
    for i, r in enumerate(rendered):
        x = (width - r.advance) // 2
        baseline = pad + round(size * 1.05) + i * line_h
        mask.paste(255, (x - r.left, baseline - r.baseline), r.mask)
    out = Image.new("RGBA", mask.size, (0, 0, 0, 0))
    if glow:
        out.paste(color("glow_1", 255), (0, 0), mask.filter(ImageFilter.GaussianBlur(max(6, size // 6))))
    out.paste(color(fill), (0, 0), mask)
    return out


def faded(img: Image.Image, alpha: float) -> Image.Image:
    if alpha >= 0.999:
        return img
    out = img.copy()
    out.putalpha(img.getchannel("A").point(lambda v: round(v * max(alpha, 0.0))))
    return out


def scaled(img: Image.Image, s: float) -> Image.Image:
    if abs(s - 1.0) < 0.004:
        return img
    return img.resize((max(1, round(img.width * s)), max(1, round(img.height * s))), Image.BILINEAR)


def paste_center(frame: Image.Image, img: Image.Image, cx: float, cy: float, scale: float = 1.0, alpha: float = 1.0):
    if alpha <= 0.01 or scale <= 0.01:
        return
    im = faded(scaled(img, scale), alpha)
    frame.paste(im, (round(cx - im.width / 2), round(cy - im.height / 2)), im)


def rounded_panel(w: int, h: int, fill: tuple, outline: tuple | None = None, radius: int = 36) -> Image.Image:
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    ImageDraw.Draw(img).rounded_rectangle((0, 0, w - 1, h - 1), radius=radius, fill=fill, outline=outline, width=4)
    return img


# ---------- templates ----------

class Card:
    def __init__(self, spec: GraphicSpec, size: tuple[int, int], backdrop: MotionBackdrop, duration: float):
        self.spec, self.size, self.backdrop, self.duration = spec, size, backdrop, max(duration, 0.5)
        self.cx = size[0] / 2
        self.setup()

    def setup(self) -> None: ...

    def draw(self, frame: Image.Image, t: float) -> None: ...

    def events(self) -> list[tuple[float, str]]:
        """(seconds into the scene, sound) for moments that should get a sound effect."""
        return []

    def frame(self, t: float) -> Image.Image:
        frame = self.backdrop.frame(t + 3.0)
        self.draw(frame, t)
        return frame

    def close(self) -> None:
        pass


class HeadlineCard(Card):
    def events(self):
        return [(0.08, "pop")]

    def setup(self):
        self.icon = render_icon(valid_icon(self.spec.icon), 230)
        lines, size = fit_lines(self.spec.headline, 140, 70, 3)
        self.text = text_image(lines, size)
        bar_w = min(self.text.width - 80, 360)
        self.bar = rounded_panel(max(bar_w, 120), 14, color("highlight"), radius=7)

    def draw(self, frame, t):
        bob = 8 * math.sin(t * 1.8)
        paste_center(frame, self.icon, self.cx, 420 + bob, scale=0.4 + 0.6 * ease_back(t / 0.35), alpha=ease_out(t / 0.2))
        p = ease_out((t - 0.12) / 0.35)
        text_y = 690 + 50 * (1 - p)
        paste_center(frame, self.text, self.cx, text_y, alpha=p)
        paste_center(frame, self.bar, self.cx, text_y + self.text.height / 2 + 6, scale=max(0.01, ease_out((t - 0.3) / 0.3)))


_NUMBER = re.compile(r"^(.*?)(\d[\d,]*(?:\.\d+)?)(.*)$")


class StatCard(Card):
    COUNT_SECONDS = 0.9

    def events(self):
        return [(self.COUNT_SECONDS, "pop")]

    def setup(self):
        self.icon = render_icon(valid_icon(self.spec.icon, "trending_up"), 150)
        m = _NUMBER.match(self.spec.number.strip())
        self.prefix, digits, self.suffix = (m.group(1), m.group(2), m.group(3)) if m else ("", "", self.spec.number)
        self.commas = "," in digits
        self.decimals = len(digits.split(".")[1]) if "." in digits else 0
        self.value = float(digits.replace(",", "")) if digits else 0.0
        _, self.num_size = fit_lines(self.spec.number, 230, 110, 1)
        label = self.spec.label or (self.spec.headline if self.spec.headline != self.spec.number else "")
        self.label = text_image(*fit_lines(label, 74, 44, 2, font=SEMI), font=SEMI) if label else None
        self._cache: dict[str, Image.Image] = {}

    def _number_text(self, p: float) -> str:
        v = self.value * ease_out(p)
        body = f"{v:,.{self.decimals}f}" if self.commas else f"{v:.{self.decimals}f}"
        return f"{self.prefix}{body}{self.suffix}".strip()

    def draw(self, frame, t):
        paste_center(frame, self.icon, self.cx, 330, scale=0.5 + 0.5 * ease_back(t / 0.3), alpha=ease_out(t / 0.2))
        text = self._number_text(t / self.COUNT_SECONDS) if self.value else self.spec.number
        img = self._cache.get(text)
        if img is None:
            img = self._cache[text] = text_image([text], self.num_size, fill="highlight")
        pulse = 1.0 + 0.06 * max(0.0, 1 - abs(t - self.COUNT_SECONDS) / 0.15)  # small "landing" pulse
        paste_center(frame, img, self.cx, 600, scale=pulse)
        if self.label:
            p = ease_out((t - 0.5) / 0.35)
            paste_center(frame, self.label, self.cx, 820 + 30 * (1 - p), alpha=p)


class QuestionCard(Card):
    def setup(self):
        mark = render_line("?", 900, font_path(BOLD))
        self.mark = Image.new("RGBA", mark.mask.size, color("glow_1")[:3] + (0,))
        self.mark.putalpha(mark.mask.point(lambda v: v * 70 // 255))
        lines, size = fit_lines(self.spec.headline, 130, 64, 3)
        self.text = text_image(lines, size)

    def draw(self, frame, t):
        paste_center(frame, self.mark, self.cx + 10 * math.sin(t * 0.9), 600, alpha=ease_out(t / 0.4))
        p = ease_out((t - 0.1) / 0.3)
        paste_center(frame, self.text, self.cx, 620, scale=1.15 - 0.15 * p, alpha=p)


class ListCard(Card):
    def setup(self):
        lines, size = fit_lines(self.spec.headline, 96, 56, 2)
        self.title = text_image(lines, size)
        self.rows = []
        for i, item in enumerate(self.spec.items[:4]):
            badge = Image.new("RGBA", (96, 96), (0, 0, 0, 0))
            ImageDraw.Draw(badge).ellipse((0, 0, 95, 95), fill=color("highlight"))
            num = render_line(str(i + 1), 56, font_path(BOLD))
            badge.paste(color("bg_top"), (48 - num.advance // 2 - num.left, 70 - num.baseline), num.mask)
            text = text_image(*fit_lines(item, 64, 38, 2, max_w=720, font=SEMI), font=SEMI, glow=False)
            row = Image.new("RGBA", (900, max(110, text.height)), (0, 0, 0, 0))
            row.paste(badge, (10, (row.height - 96) // 2), badge)
            row.paste(text, (120 - 20, (row.height - text.height) // 2), text)
            self.rows.append(row)
        n = max(1, len(self.rows))
        window = max(0.6, min(self.duration * 0.55, 2.8))  # all items visible by mid-scene
        self.reveal = [0.35 + i * (window - 0.35) / n for i in range(n)]

    def events(self):
        return [(t, "pop") for t in self.reveal]

    def draw(self, frame, t):
        p = ease_out(t / 0.3)
        paste_center(frame, self.title, self.cx, 280 + 30 * (1 - p), alpha=p)
        y = 440
        for row, start in zip(self.rows, self.reveal):
            q = ease_out((t - start) / 0.3)
            if q > 0:
                im = faded(row, q)
                frame.paste(im, (round(90 - 80 * (1 - q)), round(y)), im)
            y += row.height + 24


class VersusCard(Card):
    def events(self):
        return [(0.32, "pop")]

    def setup(self):
        w, h = 460, 520
        covered = 80  # the VS badge overlaps this much of each panel's inner edge
        self.panels = []
        for side, (text, key) in enumerate(((self.spec.left, "glow_1"), (self.spec.right, "glow_2"))):
            panel = rounded_panel(w, h, color(key, 70), outline=color(key, 230))
            label = text_image(*fit_lines(text, 84, 40, 3, max_w=w - covered - 50), glow=False)
            free_cx = (w - covered) / 2 if side == 0 else covered + (w - covered) / 2
            panel.paste(label, (round(free_cx - label.width / 2), (h - label.height) // 2), label)
            self.panels.append(panel)
        badge = Image.new("RGBA", (190, 190), (0, 0, 0, 0))
        d = ImageDraw.Draw(badge)
        d.ellipse((0, 0, 189, 189), fill=color("highlight"))
        vs = render_line("VS", 84, font_path(BOLD))
        badge.paste(color("bg_top"), (95 - vs.advance // 2 - vs.left, 125 - vs.baseline), vs.mask)
        self.badge = badge.filter(ImageFilter.SMOOTH)
        self.title = None
        if self.spec.headline and self.spec.headline not in (self.spec.left, self.spec.right):
            self.title = text_image(*fit_lines(self.spec.headline, 80, 48, 1), glow=True)

    def draw(self, frame, t):
        p = ease_out(t / 0.4)
        left, right = self.panels
        frame.paste(left, (round(60 - 500 * (1 - p)), 360), left)
        frame.paste(right, (round(self.size[0] - 60 - right.width + 500 * (1 - p)), 360), right)
        paste_center(frame, self.badge, self.cx, 620, scale=max(0.01, ease_back((t - 0.3) / 0.35)))
        if self.title:
            paste_center(frame, self.title, self.cx, 250, alpha=ease_out((t - 0.2) / 0.3))


class TimelineCard(Card):
    LINE_Y = 640

    def setup(self):
        lines, size = fit_lines(self.spec.headline, 96, 56, 2)
        self.title = text_image(lines, size)
        items = self.spec.items[:4]
        n = len(items)
        self.x0, self.x1 = 130, self.size[0] - 130
        self.nodes = []
        for i, item in enumerate(items):
            top, _, bottom = item.partition(":")
            if not bottom:
                top, bottom = str(i + 1), item
            x = self.x0 + (self.x1 - self.x0) * (i / (n - 1) if n > 1 else 0.5)
            above = text_image([top.strip()[:10]], 64, fill="highlight", glow=False)
            below = text_image(*fit_lines(bottom.strip(), 44, 30, 3, max_w=230, font=SEMI), font=SEMI, glow=False)
            self.nodes.append((x, above, below))
        self.draw_seconds = max(0.8, min(self.duration * 0.45, 2.5))  # all steps visible by mid-scene

    def events(self):
        span = max(1, self.x1 - self.x0)
        return [((x - self.x0) / span * self.draw_seconds + 0.2, "pop") for x, _, _ in self.nodes]

    def draw(self, frame, t):
        p = ease_out(t / 0.3)
        paste_center(frame, self.title, self.cx, 300 + 30 * (1 - p), alpha=p)
        progress = min(max((t - 0.2) / self.draw_seconds, 0.0), 1.0)
        x_end = self.x0 + (self.x1 - self.x0) * progress
        d = ImageDraw.Draw(frame)
        d.line([(self.x0, self.LINE_Y), (self.x1, self.LINE_Y)], fill=(60, 50, 90), width=8)
        if x_end > self.x0:
            d.line([(self.x0, self.LINE_Y), (x_end, self.LINE_Y)], fill=color("highlight")[:3], width=8)
        for x, above, below in self.nodes:
            if x_end + 1 < x:
                d.ellipse((x - 14, self.LINE_Y - 14, x + 14, self.LINE_Y + 14), fill=(60, 50, 90))
                continue
            reached = (x - self.x0) / max(1, self.x1 - self.x0) * self.draw_seconds + 0.2
            q = ease_out((t - reached) / 0.3)
            r = 14 + 8 * ease_back((t - reached) / 0.3)
            d.ellipse((x - r, self.LINE_Y - r, x + r, self.LINE_Y + r), fill=color("highlight")[:3])
            paste_center(frame, above, x, self.LINE_Y - 90 - 20 * (1 - q), alpha=q)
            paste_center(frame, below, x, self.LINE_Y + 40 + below.height / 2 + 20 * (1 - q), alpha=q)


class KineticCard(Card):
    WORD_SECONDS = 0.22

    def setup(self):
        lines, size = fit_lines(self.spec.headline, 130, 64, 4)
        f = font_path(BOLD)
        space = measure(" ", size, f)
        line_h = round(size * 1.25)
        top = 640 - (line_h * len(lines)) / 2
        self.words = []  # (cx, cy, white image, highlight image)
        for li, line in enumerate(lines):
            parts = line.split()
            widths = [measure(p, size, f) for p in parts]
            x = self.cx - (sum(widths) + space * (len(parts) - 1)) / 2
            for p, w in zip(parts, widths):
                cy = top + li * line_h + line_h / 2
                self.words.append((x + w / 2, cy, text_image([p], size), text_image([p], size, fill="highlight")))
                x += w + space
        n = max(1, len(self.words))
        step = min(0.45, max(0.15, (self.duration * 0.6) / n))
        self.starts = [0.1 + i * step for i in range(n)]

    def draw(self, frame, t):
        latest = max((i for i, s in enumerate(self.starts) if t >= s), default=-1)
        for i, ((cx, cy, white, hot), start) in enumerate(zip(self.words, self.starts)):
            p = (t - start) / self.WORD_SECONDS
            if p <= 0:
                continue
            img = hot if i == latest else white
            paste_center(frame, img, cx, cy, scale=1.5 - 0.5 * ease_out(p), alpha=ease_out(p * 1.5))


_CARDS = {"headline": HeadlineCard, "stat": StatCard, "question": QuestionCard, "list": ListCard,
          "versus": VersusCard, "timeline": TimelineCard, "kinetic": KineticCard}


def make_card(spec: GraphicSpec, size: tuple[int, int], backdrop: MotionBackdrop, duration: float) -> Card:
    return _CARDS[spec.normalized().template](spec, size, backdrop, duration)
