"""Scene backgrounds for stickman videos, painted in code: soft colours and simple doodle shapes,
so the black stick figures stay the clear focus.

A background is a place (bedroom, office, park…) at a time of day (day, evening, night). It is
painted once per scene, at 2× and scaled down for smooth edges, and stays still while the
figures move in front of it. Everything is placed relative to the ground line and the figure
size, so it fits Shorts (9:16), long videos (16:9) and thumbnails alike.
"""

from __future__ import annotations

import math
import random
from functools import lru_cache

from PIL import Image, ImageDraw

SETTINGS = {
    "plain": "plain white paper (abstract ideas, facts, lists)",
    "bedroom": "a bedroom: window, curtains, a picture on the wall",
    "living_room": "a living room: sofa, lamp, window, plant",
    "kitchen": "a kitchen: tiles, counter, cupboards, fridge",
    "office": "an office: window over the city, clock, shelf, plant",
    "classroom": "a classroom: chalkboard, clock",
    "shop": "a shop or supermarket: shelves full of products",
    "studio": "a creator's studio: ring light, camera, LED strip, poster",
    "stage": "a stage: curtains and a spotlight (shows, awards, speeches)",
    "street": "a city street: buildings, street lamp, pavement",
    "park": "a park or the countryside: grass, trees, hills, clouds",
    "beach": "a beach: sea, sand, palm tree",
}
TIMES = ("day", "evening", "night")
SS = 2

_SKY = {"day": ((150, 205, 245), (215, 238, 252)), "evening": ((245, 160, 120), (255, 222, 180)),
        "night": ((40, 52, 100), (85, 95, 150))}


def _shade(c: tuple, k: float) -> tuple:
    return tuple(max(0, min(255, round(v * k))) for v in c)


class _Painter:
    """Draws in frame coordinates on a 2× canvas."""

    def __init__(self, size: tuple[int, int], ground: float, u: float, time: str, seed: int):
        self.w, self.h = size
        self.g, self.u, self.time = ground, u, time
        self.img = Image.new("RGB", (self.w * SS, self.h * SS), (250, 250, 247))
        self.d = ImageDraw.Draw(self.img)
        self.rnd = random.Random(seed)

    def _p(self, pts):
        return [(x * SS, y * SS) for x, y in pts]

    def rect(self, x0, y0, x1, y1, fill=None, outline=None, width=0.05, radius=0.0):
        box = (x0 * SS, y0 * SS, x1 * SS, y1 * SS)
        wpx = max(1, round(width * self.u * SS)) if outline else 0
        if radius:
            self.d.rounded_rectangle(box, radius=radius * self.u * SS, fill=fill, outline=outline, width=wpx)
        else:
            self.d.rectangle(box, fill=fill, outline=outline, width=wpx)

    def ellipse(self, cx, cy, rx, ry, fill=None, outline=None, width=0.05):
        wpx = max(1, round(width * self.u * SS)) if outline else 0
        self.d.ellipse(((cx - rx) * SS, (cy - ry) * SS, (cx + rx) * SS, (cy + ry) * SS), fill=fill, outline=outline,
                       width=wpx)

    def poly(self, pts, fill=None, outline=None, width=0.05):
        self.d.polygon(self._p(pts), fill=fill)
        if outline:
            self.line(list(pts) + [pts[0]], outline, width)

    def line(self, pts, color, width=0.05):
        self.d.line(self._p(pts), fill=color, width=max(1, round(width * self.u * SS)), joint="curve")

    def gradient(self, y0, y1, top, bottom):
        y0, y1 = max(0, int(y0 * SS)), int(y1 * SS)
        for y in range(y0, y1):
            k = (y - y0) / max(1, y1 - y0)
            self.d.line((0, y, self.w * SS, y), fill=tuple(round(a + (b - a) * k) for a, b in zip(top, bottom)))

    def done(self) -> Image.Image:
        return self.img.resize((self.w, self.h), Image.LANCZOS)

    # ----- shared pieces -----
    def wall_and_floor(self, wall, floor, planks: bool = False):
        u, g = self.u, self.g
        self.rect(0, 0, self.w, g, fill=wall)
        self.rect(0, g, self.w, self.h, fill=floor)
        self.rect(0, g - 0.22 * u, self.w, g, fill=_shade(wall, 0.88))  # skirting board
        line = _shade(floor, 0.86)
        if planks:
            y = g + 0.7 * u
            while y < self.h:
                self.line([(0, y), (self.w, y)], line, 0.04)
                y += 0.9 * u + (y - g) * 0.25  # wider towards the viewer
        self.line([(0, g + 0.08 * u), (self.w, g + 0.08 * u)], (70, 70, 70), 0.06)  # the ground line

    def sky(self, y0, y1):
        top, bottom = _SKY[self.time]
        self.gradient(y0, y1, top, bottom)

    def sun_or_moon(self, x, y, r):
        if self.time == "night":
            self.ellipse(x, y, r, r, fill=(245, 240, 210))
            self.ellipse(x + 0.35 * r, y - 0.2 * r, r * 0.85, r * 0.85, fill=_SKY["night"][0])  # crescent
        elif self.time == "evening":
            self.ellipse(x, y, r * 1.1, r * 1.1, fill=(250, 140, 80))
        else:
            self.ellipse(x, y, r, r, fill=(255, 214, 90))

    def stars(self, x0, y0, x1, y1, n=14):
        if self.time != "night":
            return
        for _ in range(n):
            x, y = self.rnd.uniform(x0, x1), self.rnd.uniform(y0, y1)
            r = self.rnd.uniform(0.03, 0.07) * self.u
            self.ellipse(x, y, r, r, fill=(250, 250, 225))

    def cloud(self, x, y, s):
        if self.time == "night":
            return
        c = (255, 255, 255) if self.time == "day" else (255, 236, 220)
        for dx, dy, r in ((0, 0, 0.55), (0.55, -0.2, 0.7), (1.15, 0, 0.5), (0.55, 0.15, 0.55)):
            self.ellipse(x + dx * s, y + dy * s, r * s, r * s * 0.8, fill=c)

    def window(self, x0, y0, x1, y1, view: str = "sky", curtains=None):
        u = self.u
        self.rect(x0 - 0.12 * u, y0 - 0.12 * u, x1 + 0.12 * u, y1 + 0.12 * u, fill=(250, 250, 250))
        self.sky_box(x0, y0, x1, y1, view)
        frame = (235, 235, 235)
        self.rect(x0, y0, x1, y1, outline=(150, 150, 150), width=0.07)
        self.line([((x0 + x1) / 2, y0), ((x0 + x1) / 2, y1)], frame, 0.1)
        self.line([(x0, (y0 + y1) / 2), (x1, (y0 + y1) / 2)], frame, 0.1)
        if curtains:
            for side in (-1, 1):
                cx = x0 if side < 0 else x1
                pts = [(cx - side * 0.55 * u, y0 - 0.25 * u), (cx + side * 0.45 * u, y0 - 0.25 * u),
                       (cx + side * 0.25 * u, y1 + 0.5 * u), (cx - side * 0.55 * u, y1 + 0.5 * u)]
                self.poly(pts, fill=curtains)
                for k in (0.33, 0.66):
                    xx = pts[0][0] + (pts[1][0] - pts[0][0]) * k
                    self.line([(xx, y0 - 0.2 * u), (xx, y1 + 0.45 * u)], _shade(curtains, 0.9), 0.04)
            self.line([(x0 - 0.8 * u, y0 - 0.3 * u), (x1 + 0.8 * u, y0 - 0.3 * u)], (120, 110, 100), 0.08)

    def sky_box(self, x0, y0, x1, y1, view):
        """What a window shows: sky, the sun or moon, a cloud or a skyline (all inside the frame)."""
        top, bottom = _SKY[self.time]
        ya, yb = int(y0 * SS), int(y1 * SS)
        for y in range(ya, yb):
            k = (y - ya) / max(1, yb - ya)
            self.d.line((x0 * SS, y, x1 * SS, y), fill=tuple(round(a + (b - a) * k) for a, b in zip(top, bottom)))
        bw, bh, u = x1 - x0, y1 - y0, self.u
        self.sun_or_moon(x0 + bw * 0.72, y0 + bh * 0.3, min(bw, bh) * 0.13)
        if view != "city":
            self.cloud(x0 + bw * 0.15, y0 + bh * 0.55, bw * 0.12)
            return
        x = x0
        while x < x1 - 0.2 * u:
            right = min(x1, x + self.rnd.uniform(0.6, 1.1) * u)
            hh = self.rnd.uniform(0.35, 0.75) * bh
            self.rect(x, y1 - hh, right, y1, fill=(120, 135, 165) if self.time != "night" else (40, 50, 80))
            lit = (255, 230, 140) if self.time == "night" else (200, 215, 235)
            for row in range(3):
                wy = y1 - hh + (0.25 + 0.45 * row) * u
                if wy + 0.2 * u < y1 and x + 0.35 * u < right:
                    self.rect(x + 0.15 * u, wy, x + 0.35 * u, wy + 0.2 * u, fill=lit)
            x = right + 0.05 * u

    def clock(self, x, y, r):
        self.ellipse(x, y, r, r, fill=(255, 255, 255), outline=(110, 110, 110), width=0.07)
        self.line([(x, y), (x, y - 0.6 * r)], (90, 90, 90), 0.06)
        self.line([(x, y), (x + 0.45 * r, y + 0.1 * r)], (90, 90, 90), 0.06)

    def plant(self, x, base):
        u = self.u
        self.poly([(x - 0.45 * u, base - 0.9 * u), (x + 0.45 * u, base - 0.9 * u), (x + 0.32 * u, base),
                   (x - 0.32 * u, base)], fill=(205, 120, 80))
        for ang in (-50, -20, 10, 40, 70):
            a = math.radians(ang - 90)
            tip = (x + math.cos(a) * 1.4 * u, base - 0.9 * u + math.sin(a) * 1.4 * u)
            self.ellipse((x + tip[0]) / 2, (base - 0.9 * u + tip[1]) / 2, 0.28 * u, 0.55 * u, fill=(120, 180, 110))

    def tree(self, x, base, s=1.0):
        u = self.u * s
        self.rect(x - 0.2 * u, base - 2.6 * u, x + 0.2 * u, base, fill=(150, 105, 70))
        green = (110, 170, 95) if self.time != "night" else (55, 90, 70)
        for dx, dy, r in ((0, -3.4, 1.2), (-0.8, -2.8, 0.9), (0.8, -2.8, 0.9), (0, -2.5, 0.9)):
            self.ellipse(x + dx * u, base + dy * u, r * u, r * u, fill=green)


# ---------- the places ----------

def _bedroom(p: _Painter):
    u, g, w = p.u, p.g, p.w
    p.wall_and_floor((226, 234, 248), (214, 186, 150), planks=True)
    p.window(w * 0.08, g - 7.0 * u, w * 0.08 + 3.0 * u, g - 4.2 * u, curtains=(240, 190, 200))
    x = w - 1.0 * u - 2.4 * u  # a picture on the wall
    p.rect(x, g - 6.9 * u, x + 2.4 * u, g - 5.2 * u, fill=(250, 248, 240), outline=(170, 140, 110), width=0.12)
    p.poly([(x + 0.3 * u, g - 5.45 * u), (x + 1.1 * u, g - 6.5 * u), (x + 1.7 * u, g - 5.8 * u),
            (x + 2.1 * u, g - 5.45 * u)], fill=(150, 195, 160))


def _living_room(p: _Painter):
    u, g, w = p.u, p.g, p.w
    p.wall_and_floor((246, 236, 220), (200, 175, 145), planks=True)
    p.window(w * 0.5 - 1.5 * u, g - 7.0 * u, w * 0.5 + 1.5 * u, g - 4.6 * u, curtains=(170, 200, 190))
    sx = w - 4.2 * u  # sofa on the right
    p.rect(sx, g - 2.4 * u, sx + 4.4 * u, g - 0.3 * u, fill=(150, 170, 210), radius=0.4)
    p.rect(sx - 0.2 * u, g - 1.4 * u, sx + 4.6 * u, g - 0.2 * u, fill=(130, 150, 195), radius=0.3)
    p.rect(sx + 0.2 * u, g - 0.25 * u, sx + 0.5 * u, g, fill=(110, 90, 70))
    lx = 1.3 * u  # floor lamp on the left
    p.line([(lx, g), (lx, g - 4.0 * u)], (120, 110, 100), 0.08)
    p.poly([(lx - 0.7 * u, g - 4.0 * u), (lx + 0.7 * u, g - 4.0 * u), (lx + 0.4 * u, g - 5.0 * u),
            (lx - 0.4 * u, g - 5.0 * u)], fill=(250, 220, 150))


def _kitchen(p: _Painter):
    u, g, w = p.u, p.g, p.w
    p.wall_and_floor((236, 246, 240), (225, 225, 220))
    t = 0.8 * u  # tiles behind the counter
    y = g - 4.6 * u
    while y < g - 2.2 * u:
        p.line([(0, y), (w, y)], (210, 225, 218), 0.03)
        y += t
    x = 0.0
    while x < w:
        p.line([(x, g - 4.6 * u), (x, g - 2.2 * u)], (210, 225, 218), 0.03)
        x += t
    p.rect(0, g - 2.2 * u, w, g, fill=(240, 235, 225))  # cupboards under the counter
    p.rect(0, g - 2.35 * u, w, g - 2.05 * u, fill=(190, 160, 130))
    x = 0.4 * u
    while x < w - 1.6 * u:
        p.rect(x, g - 1.9 * u, x + 1.4 * u, g - 0.35 * u, outline=(205, 195, 180), width=0.05)
        p.line([(x + 1.15 * u, g - 1.3 * u), (x + 1.15 * u, g - 0.95 * u)], (150, 140, 130), 0.07)
        x += 1.6 * u
    for x in (0.6 * u, w - 3.6 * u):  # wall cupboards
        p.rect(x, g - 8.0 * u, x + 3.0 * u, g - 6.0 * u, fill=(245, 240, 230), outline=(205, 195, 180), width=0.05)
    p.rect(w - 2.0 * u, g - 6.2 * u, w + 0.2 * u, g, fill=(232, 238, 242), outline=(190, 200, 205), width=0.06)  # fridge
    p.line([(w - 2.0 * u, g - 4.2 * u), (w + 0.2 * u, g - 4.2 * u)], (190, 200, 205), 0.06)
    p.line([(w - 1.7 * u, g - 5.6 * u), (w - 1.7 * u, g - 4.8 * u)], (150, 160, 165), 0.09)


def _office(p: _Painter):
    u, g, w = p.u, p.g, p.w
    p.wall_and_floor((236, 237, 234), (190, 196, 204))
    p.window(w * 0.06, g - 7.2 * u, w * 0.06 + 3.4 * u, g - 4.3 * u, view="city")
    p.clock(w - 1.8 * u, g - 6.6 * u, 0.6 * u)
    sx = w - 3.6 * u  # shelf with books
    p.rect(sx, g - 4.9 * u, sx + 3.0 * u, g - 4.75 * u, fill=(170, 140, 110))
    colors = [(220, 120, 110), (120, 160, 210), (240, 200, 110), (140, 190, 150), (180, 150, 210)]
    x = sx + 0.2 * u
    for i, c in enumerate(colors):
        hgt = (0.8 + 0.15 * (i % 3)) * u
        p.rect(x, g - 4.9 * u - hgt, x + 0.38 * u, g - 4.9 * u, fill=c)
        x += 0.45 * u
    p.plant(0.9 * u, g)


def _classroom(p: _Painter):
    u, g, w = p.u, p.g, p.w
    p.wall_and_floor((245, 240, 222), (205, 185, 155), planks=True)
    x0, x1 = w * 0.1, w * 0.9
    y0, y1 = g - 7.6 * u, g - 4.6 * u
    p.rect(x0 - 0.15 * u, y0 - 0.15 * u, x1 + 0.15 * u, y1 + 0.15 * u, fill=(160, 120, 80))
    p.rect(x0, y0, x1, y1, fill=(70, 115, 90))
    chalk = (215, 230, 220)
    p.line([(x0 + 0.6 * u, y0 + 0.8 * u), (x0 + 1.4 * u, y0 + 0.8 * u)], chalk, 0.06)  # a + b = c, a doodle
    p.line([(x0 + 1.0 * u, y0 + 0.4 * u), (x0 + 1.0 * u, y0 + 1.2 * u)], chalk, 0.06)
    p.line([(x0 + 1.9 * u, y0 + 0.7 * u), (x0 + 2.6 * u, y0 + 0.7 * u)], chalk, 0.06)
    p.line([(x0 + 1.9 * u, y0 + 0.95 * u), (x0 + 2.6 * u, y0 + 0.95 * u)], chalk, 0.06)
    p.ellipse(x1 - 1.4 * u, y0 + 1.4 * u, 0.6 * u, 0.6 * u, outline=chalk, width=0.06)
    p.line([(x0 + 0.6 * u, y1 - 0.7 * u), (x0 + 1.4 * u, y1 - 1.3 * u), (x0 + 2.2 * u, y1 - 0.9 * u),
            (x0 + 3.0 * u, y1 - 1.5 * u)], chalk, 0.06)
    p.rect(x0, y1 + 0.15 * u, x1, y1 + 0.3 * u, fill=(150, 110, 75))
    p.clock(w * 0.5, y0 - 0.9 * u, 0.5 * u)


def _shop(p: _Painter):
    u, g, w = p.u, p.g, p.w
    p.wall_and_floor((250, 242, 228), (220, 215, 205))
    for row in range(3):
        y = g - (2.0 + 1.9 * row) * u
        p.rect(0, y, w, y + 0.18 * u, fill=(175, 145, 115))
        x = 0.3 * u + (row % 2) * 0.4 * u
        k = 0
        while x < w - 0.6 * u:
            c = [(230, 110, 100), (110, 170, 220), (250, 200, 90), (130, 195, 140), (210, 150, 210)][(k + row) % 5]
            hgt = (0.9 + 0.3 * ((k * 7 + row) % 3)) * u
            wid = (0.5 + 0.2 * ((k * 3 + row) % 2)) * u
            if (k + row) % 3 == 0:
                p.rect(x, y - hgt, x + wid, y, fill=c, radius=0.15)  # a bottle
            else:
                p.rect(x, y - hgt * 0.8, x + wid, y, fill=c)  # a box
            x += wid + 0.15 * u
            k += 1


def _studio(p: _Painter):
    u, g, w = p.u, p.g, p.w
    p.wall_and_floor((232, 226, 246), (175, 165, 195))
    p.line([(0, g - 8.0 * u), (w, g - 8.0 * u)], (240, 120, 200), 0.14)  # LED strip
    px = w * 0.08  # a play-button poster
    p.rect(px, g - 7.0 * u, px + 2.2 * u, g - 5.4 * u, fill=(255, 255, 255), radius=0.2)
    p.rect(px + 0.5 * u, g - 6.6 * u, px + 1.7 * u, g - 5.8 * u, fill=(230, 50, 50), radius=0.25)
    p.poly([(px + 0.95 * u, g - 6.45 * u), (px + 0.95 * u, g - 5.95 * u), (px + 1.35 * u, g - 6.2 * u)],
           fill=(255, 255, 255))
    rx = w - 1.6 * u  # ring light on a stand
    p.line([(rx, g), (rx, g - 4.5 * u)], (110, 105, 120), 0.08)
    p.ellipse(rx, g - 5.4 * u, 0.9 * u, 0.9 * u, outline=(255, 245, 210), width=0.25)
    for side in (-1, 1):
        p.line([(rx, g - 1.0 * u), (rx + side * 0.6 * u, g)], (110, 105, 120), 0.07)


def _stage(p: _Painter):
    u, g, w = p.u, p.g, p.w
    p.rect(0, 0, w, p.h, fill=(70, 55, 85))
    p.poly([(w * 0.5 - 0.8 * u, 0), (w * 0.5 + 0.8 * u, 0), (w * 0.5 + 3.6 * u, g), (w * 0.5 - 3.6 * u, g)],
           fill=(250, 238, 190))  # spotlight beam
    p.ellipse(w * 0.5, g + 0.4 * u, 3.8 * u, 0.6 * u, fill=(255, 245, 205))
    for side in (0, 1):  # red curtains
        x0, x1 = (0, w * 0.2) if side == 0 else (w * 0.8, w)
        p.rect(x0, 0, x1, p.h, fill=(190, 50, 60))
        x = x0 + 0.4 * u
        while x < x1:
            p.line([(x, 0), (x, p.h)], (160, 35, 45), 0.08)
            x += 0.7 * u
    p.rect(0, 0, w, 0.9 * u, fill=(170, 40, 50))
    p.rect(0, g, w * 0.2, p.h, fill=(120, 80, 60))
    p.rect(w * 0.8, g, w, p.h, fill=(120, 80, 60))
    p.line([(0, g + 0.08 * u), (w, g + 0.08 * u)], (70, 70, 70), 0.06)


def _street(p: _Painter):
    u, g, w = p.u, p.g, p.w
    p.sky(0, g)
    p.stars(0, 0, w, g - 6 * u)
    p.sun_or_moon(w * 0.8, g - 8.6 * u, 0.8 * u)
    p.cloud(w * 0.12, g - 8.8 * u, 0.9 * u)
    x = -0.5 * u
    k = 0
    pastel = [(235, 200, 180), (200, 215, 235), (235, 225, 190), (205, 225, 205), (225, 205, 225)]
    while x < w:
        bw = (1.8 + (k * 7 % 3) * 0.5) * u
        bh = (3.6 + (k * 5 % 4) * 0.9) * u
        col = pastel[k % len(pastel)] if p.time != "night" else _shade(pastel[k % len(pastel)], 0.55)
        p.rect(x, g - 0.6 * u - bh, x + bw, g - 0.6 * u, fill=col)
        lit = (255, 225, 140) if p.time == "night" else _shade(col, 0.85)
        yy = g - 0.6 * u - bh + 0.5 * u
        while yy < g - 1.6 * u:
            xx = x + 0.35 * u
            while xx < x + bw - 0.6 * u:
                p.rect(xx, yy, xx + 0.4 * u, yy + 0.55 * u, fill=lit)
                xx += 0.75 * u
            yy += 1.0 * u
        x += bw + 0.1 * u
        k += 1
    p.rect(0, g - 0.6 * u, w, g, fill=(200, 200, 198))  # pavement
    p.rect(0, g, w, p.h, fill=(150, 150, 155))  # road
    y = g + 1.2 * u
    x = 0.3 * u
    while x < w:
        p.rect(x, y, x + 1.0 * u, y + 0.15 * u, fill=(240, 240, 240))
        x += 1.8 * u
    p.line([(0, g + 0.08 * u), (w, g + 0.08 * u)], (70, 70, 70), 0.06)
    lx = w - 1.2 * u  # street lamp
    p.line([(lx, g), (lx, g - 5.8 * u)], (90, 95, 105), 0.12)
    p.line([(lx, g - 5.8 * u), (lx - 0.7 * u, g - 5.8 * u)], (90, 95, 105), 0.1)
    p.ellipse(lx - 0.75 * u, g - 5.55 * u, 0.3 * u, 0.2 * u,
              fill=(255, 230, 150) if p.time != "day" else (235, 235, 225))


def _park(p: _Painter):
    u, g, w = p.u, p.g, p.w
    p.sky(0, g)
    p.stars(0, 0, w, g - 5 * u)
    p.sun_or_moon(w * 0.78, g - 8.4 * u, 0.85 * u)
    p.cloud(w * 0.1, g - 8.2 * u, 0.9 * u)
    p.cloud(w * 0.5, g - 9.3 * u, 0.6 * u)
    hill = (175, 215, 150) if p.time != "night" else (70, 100, 85)
    p.ellipse(w * 0.2, g + 0.5 * u, w * 0.55, 2.6 * u, fill=hill)
    p.ellipse(w * 0.85, g + 0.6 * u, w * 0.5, 2.0 * u, fill=_shade(hill, 0.94))
    p.tree(1.2 * u, g, 1.0)
    p.tree(w - 1.3 * u, g, 1.15)
    grass = (160, 205, 125) if p.time != "night" else (60, 90, 70)
    p.rect(0, g, w, p.h, fill=grass)
    for k in range(int(w / u) + 1):  # tufts of grass
        x = k * u + 0.3 * u
        y = g + (0.6 + (k * 37 % 5) * 0.5) * u
        p.line([(x - 0.12 * u, y), (x, y - 0.3 * u), (x + 0.12 * u, y)], _shade(grass, 0.82), 0.04)
    p.line([(0, g + 0.08 * u), (w, g + 0.08 * u)], (70, 90, 60), 0.06)


def _beach(p: _Painter):
    u, g, w = p.u, p.g, p.w
    p.sky(0, g - 1.6 * u)
    p.stars(0, 0, w, g - 6 * u)
    p.sun_or_moon(w * 0.75, g - 7.8 * u, 0.9 * u)
    p.cloud(w * 0.12, g - 8.0 * u, 0.8 * u)
    sea = (110, 185, 225) if p.time != "night" else (40, 60, 105)
    p.rect(0, g - 1.6 * u, w, g, fill=sea)
    for k in range(6):
        y = g - (1.3 - 0.2 * k) * u
        x = (k * 1.7 % 4) * u
        while x < w:
            p.line([(x, y), (x + 0.5 * u, y - 0.08 * u), (x + 1.0 * u, y)], _shade(sea, 1.15), 0.04)
            x += 2.6 * u
    sand = (240, 222, 175) if p.time != "night" else (150, 140, 120)
    p.rect(0, g, w, p.h, fill=sand)
    p.line([(0, g + 0.08 * u), (w, g + 0.08 * u)], _shade(sand, 0.7), 0.06)
    tx = 1.0 * u  # a palm tree
    p.line([(tx, g), (tx + 0.4 * u, g - 2.5 * u), (tx + 0.9 * u, g - 4.6 * u)], (150, 110, 75), 0.3)
    for ang in (-160, -120, -60, -20, 20):
        a = math.radians(ang)
        p.line([(tx + 0.9 * u, g - 4.6 * u), (tx + 0.9 * u + math.cos(a) * 1.6 * u, g - 4.6 * u + math.sin(a) * 0.9 * u
                                              + 0.5 * u)], (90, 160, 90), 0.25)


_PAINT = {"bedroom": _bedroom, "living_room": _living_room, "kitchen": _kitchen, "office": _office,
          "classroom": _classroom, "shop": _shop, "studio": _studio, "stage": _stage, "street": _street,
          "park": _park, "beach": _beach}


@lru_cache(maxsize=32)
def backdrop(setting: str, time: str, size: tuple[int, int], ground: float, u: float, seed: int = 0) -> Image.Image | None:
    """The painted background for a scene, or None for plain paper."""
    paint = _PAINT.get(setting)
    if paint is None:
        return None
    p = _Painter(size, ground, u, time if time in TIMES else "day", seed)
    paint(p)
    return p.done()
