"""Code-drawn stick-figure scenes for the Stickman tab: free, offline, instant, and the same
character in every scene.

A scene is one main stick figure in an animated pose with a facial expression, up to two props
(Material icons: in the hand, floating above, in a thought bubble, standing beside it, or running
after it on little legs; ringing props shake), optionally a friend or a small crowd, and an
optional big label (a key number or word, or a screenplay's on-screen text). In screenplays the
figures move their mouths while their lines are spoken, and each character keeps a look.
Everything is drawn black on near-white paper. Lines are drawn at 2× and scaled down, which
gives smooth edges with Pillow alone.

Angles: 0° points down, 90° right, 180° up, -90° left (screen space, y down).
"""

from __future__ import annotations

import math
import re
from dataclasses import asdict, dataclass, field, fields, replace
from functools import lru_cache

from PIL import Image, ImageDraw, ImageFilter

from app.brand import font_path
from app.render.backdrops import SETTINGS, TIMES, backdrop
from app.render.graphics import ease_back, ease_out
from app.render.icons import ICON_FONT, _codepoints, valid_icon
from app.render.text import render_line

SS = 2  # supersampling factor for smooth lines
PAPER = (252, 252, 249)
INK = (17, 17, 17)
CROWD_INK = (150, 150, 150)
WHITE = (255, 255, 255)
_HALO = [0 if v < 6 else min(255, v * 12) for v in range(256)]  # blurred lines → a soft white edge
MARKER = (255, 214, 64)  # highlighter behind labels
LABEL_FONT = "Poppins-Black.ttf"

# Body proportions in figure units (U). Standing height ≈ 5.7 U.
HEAD_R, NECK_GAP, TORSO, SHOULDER = 0.66, 0.06, 2.0, 0.3
UPPER_ARM, FOREARM, THIGH, SHIN = 1.1, 1.0, 1.25, 1.25

POSES = {
    "stand": "standing relaxed",
    "talk": "explaining something, one hand gesturing (mouth moves)",
    "wave": "waving hello",
    "point": "pointing at something on the right (a prop placed right)",
    "present": "open hand presenting something on the right (a prop placed right)",
    "think": "hand on chin, thinking",
    "celebrate": "jumping with both arms up, celebrating",
    "shrug": "shrugging, 'who knows?'",
    "walk": "walking across the frame",
    "run": "running fast (speed lines)",
    "sad": "head down, arms hanging, sad",
    "shocked": "hands up by the head, shocked",
    "angry": "hands on hips, angry, shaking",
    "dance": "dancing",
    "hold_up": "holding the hand prop up high over the head, proud (trophy, award)",
    "carry": "carrying the hand prop in front with both hands (money bag, box)",
    "sit_desk": "sitting at a desk working; the hand prop sits on the desk (computer, phone, camera)",
    "sleep": "lying asleep in bed (Zzz)",
    "throw": "throwing the hand prop away (it flies off)",
}
EXPRESSIONS = ("happy", "big_smile", "neutral", "sad", "shocked", "angry", "thinking", "smirk", "sleepy")
PLACES = ("hand", "above", "thought", "left", "right", "chase")
MOTIONS = ("none", "shake")  # shake: ringing / buzzing
SECOND = ("none", "friend", "crowd")
LOOKS = ("plain", "hair", "cap", "glasses")
FIGURES = ("main", "friend")

# A dash of colour on some props; everything else is ink.
ICON_TINT = {
    "attach_money": (46, 158, 68), "paid": (46, 158, 68), "savings": (46, 158, 68),
    "favorite": (225, 48, 64), "local_fire_department": (245, 110, 20), "warning": (240, 160, 0),
    "emoji_events": (240, 172, 0), "star": (240, 172, 0), "workspace_premium": (240, 172, 0),
    "military_tech": (240, 172, 0), "lightbulb": (240, 172, 0), "diamond": (40, 150, 230),
    "thumb_up": (40, 120, 230), "play_circle": (230, 40, 40), "smart_display": (230, 40, 40),
    "subscriptions": (230, 40, 40), "rocket_launch": (230, 80, 40), "alarm": (215, 50, 40),
    "coffee": (125, 78, 45), "cake": (230, 90, 150), "fastfood": (235, 130, 30), "local_pizza": (235, 130, 30),
    "icecream": (235, 110, 160), "wb_sunny": (245, 170, 0), "water_drop": (40, 140, 230),
}
_EMOJI = re.compile("[\U0001F000-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF\uFE0F\u200D\u20E3]")


@dataclass
class StickSpec:
    pose: str = "stand"
    expression: str = "happy"
    props: list[dict] = field(default_factory=list)  # [{"icon": ..., "place": ...}], at most 2
    second: str = "none"  # "friend" (a second figure on the left) or "crowd" (small cheering figures)
    second_pose: str = "stand"
    second_expression: str = "happy"
    label: str = ""  # optional big text: a key number or 1-3 words from the narration
    look: str = "plain"  # the main figure's look (hair, cap, glasses)
    second_look: str = "plain"
    talk: list = field(default_factory=list)  # [[start, end, "main"|"friend"], ...]: when each one speaks
    setting: str = "plain"  # the background: see app.render.backdrops.SETTINGS
    time: str = "day"  # day | evening | night

    def __post_init__(self) -> None:
        self.pose = self.pose if self.pose in POSES else "stand"
        self.expression = self.expression if self.expression in EXPRESSIONS else "happy"
        self.second = self.second if self.second in SECOND else "none"
        self.second_pose = self.second_pose if self.second_pose in POSES else "stand"
        self.second_expression = self.second_expression if self.second_expression in EXPRESSIONS else "happy"
        self.label = " ".join(_EMOJI.sub("", str(self.label or "")).split())[:48]
        self.look = self.look if self.look in LOOKS else "plain"
        self.setting = self.setting if self.setting in SETTINGS else "plain"
        self.time = self.time if self.time in TIMES else "day"
        if self.pose == "sleep" and self.setting == "plain":
            self.setting = "bedroom"
        self.second_look = self.second_look if self.second_look in LOOKS else "plain"
        talk = []
        for item in self.talk or []:
            try:
                a, b, who = float(item[0]), float(item[1]), str(item[2])
            except (TypeError, ValueError, IndexError):
                continue
            if who in FIGURES and b > a:
                talk.append([round(a, 3), round(b, 3), who])
        self.talk = talk
        props, used = [], set()
        for p in self.props or []:
            if not isinstance(p, dict) or not str(p.get("icon") or "").strip():
                continue
            place = p.get("place") if p.get("place") in PLACES else "hand"
            if place in used:  # one prop per place
                continue
            used.add(place)
            motion = p.get("motion") if p.get("motion") in MOTIONS else "none"
            props.append({"icon": valid_icon(p.get("icon"), "star"), "place": place, "motion": motion})
        if self.pose == "throw" and not any(p["place"] == "hand" for p in props):
            thrown = next((p for p in props if p["place"] in ("left", "right", "chase", "above")), None)
            if thrown:  # throwing needs something in the hand
                thrown["place"] = "hand"
        self.props = props[:2]

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict | None) -> StickSpec:
        d = d or {}
        return cls(**{f.name: d[f.name] for f in fields(cls) if d.get(f.name) is not None})


# ---------- poses ----------

@dataclass(frozen=True)
class Pose:
    lean: float = 0.0  # torso tilt from upright, degrees (+ = towards the right)
    tilt: float = 0.0  # head tilt, degrees
    drop: float = 0.0  # head sinks into the shoulders (sad), units
    la: tuple = (-15.0, -6.0)  # screen-left arm: upper arm, forearm
    ra: tuple = (15.0, 6.0)
    ll: tuple = (-9.0, -3.0)  # screen-left leg: thigh, shin
    rl: tuple = (9.0, 3.0)
    jump: float = 0.0  # units off the ground
    x: float = 0.0  # sideways shift, units
    look: float = 0.0  # where the eyes look: -1 left … 1 right
    mouth_open: float = 0.0  # 0..1 (talking)


def _lerp(a, b, k):
    if isinstance(a, tuple):
        return tuple(_lerp(x, y, k) for x, y in zip(a, b))
    return a + (b - a) * k


def _mix(a: Pose, b: Pose, k: float) -> Pose:
    return Pose(**{f.name: _lerp(getattr(a, f.name), getattr(b, f.name), k) for f in fields(Pose)})


def mirror(p: Pose) -> Pose:
    """The same pose facing the other way."""
    neg = lambda t: tuple(-v for v in t)  # noqa: E731
    return replace(p, lean=-p.lean, tilt=-p.tilt, la=neg(p.ra), ra=neg(p.la), ll=neg(p.rl), rl=neg(p.ll),
                   x=-p.x, look=-p.look)


_HANG = dict(la=(-15.0, -6.0), ra=(15.0, 6.0))
# name: (keyframe A, keyframe B, seconds per back-and-forth)
_KEYS: dict[str, tuple[Pose, Pose, float]] = {
    "stand": (Pose(), Pose(la=(-18.0, -8.0), ra=(18.0, 8.0), jump=-0.03), 2.4),
    "talk": (Pose(ra=(40.0, 100.0), look=0.3), Pose(ra=(52.0, 135.0), look=0.3, mouth_open=1.0), 0.8),
    "wave": (Pose(ra=(140.0, 150.0), tilt=4, look=0.2), Pose(ra=(140.0, 200.0), tilt=4, look=0.2), 0.55),
    "point": (Pose(ra=(90.0, 88.0), look=1.0, lean=3), Pose(ra=(93.0, 92.0), look=1.0, lean=4, jump=0.03), 1.2),
    "present": (Pose(ra=(60.0, 110.0), look=0.8, tilt=5), Pose(ra=(64.0, 120.0), look=0.8, tilt=7), 1.6),
    "think": (Pose(la=(-10.0, -4.0), ra=(60.0, 225.0), tilt=7, look=0.7),
              Pose(la=(-10.0, -4.0), ra=(60.0, 222.0), tilt=11, look=0.7), 2.6),
    "celebrate": (Pose(la=(-150.0, -165.0), ra=(150.0, 165.0)),
                  Pose(la=(-140.0, -150.0), ra=(140.0, 150.0), jump=0.45, ll=(-25.0, -2.0), rl=(25.0, 2.0)), 0.55),
    "shrug": (Pose(la=(-50.0, -115.0), ra=(50.0, 115.0), tilt=-6), Pose(la=(-54.0, -122.0), ra=(54.0, 122.0),
                                                                         tilt=6, jump=0.04), 1.4),
    "walk": (Pose(ll=(-24.0, -24.0), rl=(6.0, 6.0), la=(-6.0, 0.0), ra=(24.0, 14.0), look=1.0),
             Pose(ll=(-6.0, -6.0), rl=(24.0, 24.0), la=(-24.0, -14.0), ra=(6.0, 0.0), look=1.0, jump=0.06), 0.7),
    "run": (Pose(lean=14, ll=(-40.0, -95.0), rl=(50.0, 5.0), la=(-35.0, 40.0), ra=(45.0, 135.0), look=1.0),
            Pose(lean=14, ll=(50.0, 5.0), rl=(-40.0, -95.0), la=(45.0, 135.0), ra=(-35.0, 40.0), look=1.0,
                 jump=0.12), 0.45),
    "sad": (Pose(la=(-12.0, -4.0), ra=(12.0, 4.0), drop=0.15, tilt=-8, lean=-2, look=-0.2),
            Pose(la=(-13.0, -5.0), ra=(13.0, 5.0), drop=0.18, tilt=-10, lean=2, look=-0.2), 3.2),
    "shocked": (Pose(la=(-125.0, -175.0), ra=(125.0, 175.0), x=-0.02), Pose(la=(-128.0, -178.0),
                                                                          ra=(128.0, 178.0), x=0.02), 0.14),
    "angry": (Pose(la=(-45.0, 50.0), ra=(45.0, -50.0), x=-0.03, tilt=-3),
              Pose(la=(-45.0, 50.0), ra=(45.0, -50.0), x=0.03, tilt=3), 0.18),
    "dance": (Pose(la=(-150.0, -170.0), ra=(20.0, 40.0), lean=-8, ll=(-25.0, -10.0), rl=(8.0, 3.0)),
              Pose(la=(-20.0, -40.0), ra=(150.0, 170.0), lean=8, ll=(-8.0, -3.0), rl=(25.0, 10.0), jump=0.12), 0.8),
    "hold_up": (Pose(la=(-140.0, 172.0), ra=(140.0, -172.0)), Pose(la=(-138.0, 170.0), ra=(138.0, -170.0),
                                                                 jump=0.08), 1.2),
    "carry": (Pose(la=(-25.0, 45.0), ra=(25.0, -45.0), look=0.3), Pose(la=(-25.0, 45.0), ra=(25.0, -45.0),
                                                                       look=0.3, jump=0.05), 0.9),
    "sit_desk": (Pose(ll=(80.0, 2.0), rl=(88.0, 5.0), la=(55.0, 95.0), ra=(65.0, 100.0), look=1.0),
                 Pose(ll=(80.0, 2.0), rl=(88.0, 5.0), la=(55.0, 102.0), ra=(65.0, 94.0), look=1.0), 0.3),
    # drawn lying down (see StickScene): arms along the body, legs straight
    "sleep": (Pose(la=(-6.0, -2.0), ra=(6.0, 2.0), ll=(-3.0, -1.0), rl=(3.0, 1.0)),
              Pose(la=(-7.0, -3.0), ra=(7.0, 3.0), ll=(-3.0, -1.0), rl=(3.0, 1.0)), 3.0),
    # wind-up and release, played once (see pose_at)
    "throw": (Pose(ra=(150.0, 205.0), la=(-35.0, -20.0), lean=-6, look=1.0),
              Pose(ra=(80.0, 85.0), la=(-25.0, -10.0), lean=10, look=1.0, ll=(-14.0, -6.0), rl=(14.0, 4.0)), 0.0),
}
THROW_AT = 0.42  # seconds into the scene when the prop leaves the hand


def pose_at(name: str, t: float, duration: float, phase: float = 0.0) -> Pose:
    if name == "throw":  # a single swing, then the arm stays out
        a, b, _ = _KEYS["throw"]
        return _mix(a, b, ease_out((t - 0.15) / (THROW_AT - 0.1)))
    a, b, period = _KEYS.get(name, _KEYS["stand"])
    k = 0.5 - 0.5 * math.cos(2 * math.pi * (t / period + phase))
    p = _mix(a, b, k)
    if name == "walk":  # stroll across the frame during the scene
        p = replace(p, x=-1.2 + 2.4 * min(max(t / max(duration, 0.1), 0.0), 1.0))
    return p


def _vec(angle: float) -> tuple[float, float]:
    r = math.radians(angle)
    return math.sin(r), math.cos(r)


def skeleton(p: Pose, cx: float, ground: float, u: float) -> dict[str, tuple[float, float]]:
    """Joint positions in pixels for a figure standing on ``ground`` at ``cx``."""
    def reach(a1, a2):
        return THIGH * _vec(a1)[1] + SHIN * _vec(a2)[1]

    hip = (cx + p.x * u, ground - (max(reach(*p.ll), reach(*p.rl)) + p.jump) * u)

    def go(start, angle, length):
        dx, dy = _vec(angle)
        return start[0] + dx * length * u, start[1] + dy * length * u

    neck = go(hip, 180 - p.lean, TORSO)
    head = go(neck, 180 - p.lean - p.tilt, HEAD_R + NECK_GAP - p.drop)
    shoulder = go(neck, -p.lean, SHOULDER)
    j = {"hip": hip, "neck": neck, "head": head, "shoulder": shoulder}
    for side in ("l", "r"):
        arm, leg = getattr(p, f"{side}a"), getattr(p, f"{side}l")
        j[f"{side}elbow"] = go(shoulder, arm[0], UPPER_ARM)
        j[f"{side}hand"] = go(j[f"{side}elbow"], arm[1], FOREARM)
        j[f"{side}knee"] = go(hip, leg[0], THIGH)
        j[f"{side}foot"] = go(j[f"{side}knee"], leg[1], SHIN)
    return j


# ---------- drawing ----------

def _stroke(d: ImageDraw.ImageDraw, pts, w: float) -> None:
    pts = [(round(x), round(y)) for x, y in pts]
    d.line(pts, fill=255, width=max(1, round(w)), joint="curve")
    r = w / 2
    for x, y in (pts[0], pts[-1]):
        d.ellipse((x - r, y - r, x + r, y + r), fill=255)


def draw_figure(d: ImageDraw.ImageDraw, j: dict, u: float, expression: str, p: Pose, t: float,
                look: str = "plain", fill: ImageDraw.ImageDraw | None = None) -> None:
    """Draws a figure (already in supersampled pixels) onto a mask; ``fill`` gets the inside of the head."""
    w = 0.17 * u
    _stroke(d, [j["hip"], j["neck"]], w)
    for s in ("l", "r"):
        _stroke(d, [j["shoulder"], j[f"{s}elbow"], j[f"{s}hand"]], w)
        _stroke(d, [j["hip"], j[f"{s}knee"], j[f"{s}foot"]], w)
    hx, hy = j["head"]
    r = HEAD_R * u
    d.ellipse((hx - r, hy - r, hx + r, hy + r), fill=0, outline=255, width=max(1, round(w)))
    if fill is not None:  # a white face in front of a painted background
        fill.ellipse((hx - r, hy - r, hx + r, hy + r), fill=255)
    _face(d, hx, hy, r, expression, p, t)
    _look(d, hx, hy, r, w, look, p)


def _look(d: ImageDraw.ImageDraw, hx: float, hy: float, r: float, w: float, look: str, p: Pose) -> None:
    """What tells two characters apart: long hair, a cap or glasses."""
    if look == "hair":
        d.arc((hx - 1.12 * r, hy - 1.12 * r, hx + 1.12 * r, hy + 1.12 * r), 185, 355, fill=255, width=round(w * 1.5))
        for side in (-1, 1):
            _stroke(d, [(hx + side * 1.05 * r, hy - 0.2 * r), (hx + side * 1.2 * r, hy + 0.6 * r),
                        (hx + side * 1.0 * r, hy + 1.45 * r)], w)
    elif look == "cap":
        d.chord((hx - 1.04 * r, hy - 1.04 * r, hx + 1.04 * r, hy + 1.04 * r), 195, 345, fill=255)
        brim = 1 if p.look >= 0 else -1
        y = hy - 0.28 * r
        _stroke(d, [(hx - brim * 0.3 * r, y), (hx + brim * 1.55 * r, y + 0.05 * r)], w)
    elif look == "glasses":
        gw = max(1, round(0.09 * r))
        look_x = p.look * 0.16 * r
        for side in (-1, 1):
            ex = hx + side * 0.32 * r + look_x
            d.ellipse((ex - 0.24 * r, hy - 0.32 * r, ex + 0.24 * r, hy + 0.16 * r), outline=255, width=gw)
        d.line((hx - 0.08 * r + look_x, hy - 0.1 * r, hx + 0.08 * r + look_x, hy - 0.1 * r), fill=255, width=gw)


def _face(d: ImageDraw.ImageDraw, hx: float, hy: float, r: float, expression: str, p: Pose, t: float) -> None:
    fw = max(1, round(0.11 * r))
    look = p.look * 0.16 * r
    eye_y = hy - (0.2 if expression == "thinking" else 0.08) * r
    if expression == "sleepy":  # closed eyes and a small snoring mouth (or mumbling, if talking)
        for side in (-1, 1):
            ex = hx + side * 0.3 * r
            d.arc((ex - 0.14 * r, eye_y - 0.12 * r, ex + 0.14 * r, eye_y + 0.1 * r), 20, 160, fill=255, width=fw)
        open_ = 0.16 if p.mouth_open > 0.5 else 0.06 + 0.05 * (1 + math.sin(2 * math.pi * t / 3.0))
        d.ellipse((hx - 0.1 * r, hy + 0.32 * r, hx + 0.1 * r, hy + (0.36 + open_) * r), outline=255, width=fw)
        return
    blink = (t % 3.7) < 0.12  # an occasional blink keeps the face alive
    er = (0.13 if expression == "shocked" else 0.095) * r
    for side in (-1, 1):
        ex = hx + side * 0.3 * r + look
        if blink:
            d.line((ex - er, eye_y, ex + er, eye_y), fill=255, width=fw)
        else:
            d.ellipse((ex - er, eye_y - er * (1.25 if expression == "shocked" else 1), ex + er,
                       eye_y + er * (1.25 if expression == "shocked" else 1)), fill=255)
    if expression == "angry":
        for side in (-1, 1):
            ex = hx + side * 0.3 * r + look
            d.line((ex - side * 0.2 * r, eye_y - 0.32 * r, ex + side * 0.12 * r, eye_y - 0.16 * r), fill=255, width=fw)
    if expression == "shocked":
        for side in (-1, 1):
            ex = hx + side * 0.3 * r + look
            d.arc((ex - 0.18 * r, eye_y - 0.5 * r, ex + 0.18 * r, eye_y - 0.2 * r), 200, 340, fill=255, width=fw)
    mx, my = hx + look * 0.8, hy + 0.36 * r
    if p.mouth_open > 0.5:  # talking
        d.ellipse((mx - 0.17 * r, my - 0.1 * r, mx + 0.17 * r, my + 0.16 * r), outline=255, width=fw)
    elif expression == "happy":
        d.arc((mx - 0.3 * r, my - 0.3 * r, mx + 0.3 * r, my + 0.12 * r), 20, 160, fill=255, width=fw)
    elif expression == "big_smile":
        d.chord((mx - 0.32 * r, my - 0.22 * r, mx + 0.32 * r, my + 0.24 * r), 0, 180, fill=255)
    elif expression == "sad":
        d.arc((mx - 0.26 * r, my + 0.02 * r, mx + 0.26 * r, my + 0.36 * r), 200, 340, fill=255, width=fw)
    elif expression == "shocked":
        d.ellipse((mx - 0.13 * r, my - 0.08 * r, mx + 0.13 * r, my + 0.24 * r), outline=255, width=fw)
    elif expression == "angry":
        d.arc((mx - 0.24 * r, my + 0.04 * r, mx + 0.24 * r, my + 0.3 * r), 205, 335, fill=255, width=fw)
    elif expression == "smirk":
        d.arc((mx - 0.1 * r, my - 0.2 * r, mx + 0.34 * r, my + 0.1 * r), 30, 150, fill=255, width=fw)
    elif expression == "thinking":
        d.line((mx - 0.05 * r, my + 0.06 * r, mx + 0.22 * r, my), fill=255, width=fw)
    else:  # neutral
        d.line((mx - 0.18 * r, my + 0.04 * r, mx + 0.18 * r, my + 0.04 * r), fill=255, width=fw)


@lru_cache(maxsize=128)
def prop_image(icon: str, size: int) -> Image.Image:
    """An icon as an RGBA sticker: its tint (or ink) with a thin white outline."""
    char = _codepoints()[valid_icon(icon, "star")]
    ti = render_line(char, size, font_path(ICON_FONT))
    pad = 6
    mask = Image.new("L", (ti.mask.width + 2 * pad, ti.mask.height + 2 * pad), 0)
    mask.paste(ti.mask, (pad, pad))
    out = Image.new("RGBA", mask.size, (0, 0, 0, 0))
    out.paste(ICON_TINT.get(icon, INK) + (255,), (0, 0), mask)
    return out


def _label_lines(text: str) -> list[str]:
    """Long on-screen text goes on two balanced lines."""
    words = text.split()
    if len(text) <= 16 or len(words) < 2:
        return [text]
    best = min(range(1, len(words)), key=lambda i: abs(len(" ".join(words[:i])) - len(" ".join(words[i:]))))
    return [" ".join(words[:best]), " ".join(words[best:])]


def _marker_line(text: str, size: int) -> Image.Image:
    ti = render_line(text, size, font_path(LABEL_FONT))
    padx, pady = size // 3, size // 5
    w, h = ti.mask.width + 2 * padx, ti.mask.height + 2 * pady
    out = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(out)
    top = pady + ti.mask.height * 0.45
    d.polygon([(padx * 0.4, top + 6), (w - padx * 0.3, top - 4), (w - padx * 0.5, h - pady * 0.6),
               (padx * 0.6, h - pady * 0.4)], fill=MARKER + (255,))
    out.paste(INK + (255,), (padx, pady), ti.mask)
    return out


@lru_cache(maxsize=64)
def label_image(text: str, size: int) -> Image.Image:
    """Big black text over a yellow highlighter stroke (two lines when long)."""
    lines = _label_lines(text)
    if len(lines) == 1:
        return _marker_line(text, size)
    size = round(size * 0.82)
    parts = [_marker_line(line, size) for line in lines]
    gap = -round(size * 0.12)
    out = Image.new("RGBA", (max(p.width for p in parts), sum(p.height for p in parts) + gap), (0, 0, 0, 0))
    y = 0
    for part in parts:
        out.alpha_composite(part, ((out.width - part.width) // 2, max(0, y)))
        y += part.height + gap
    return out


def _paste(frame: Image.Image, img: Image.Image, cx: float, cy: float, scale: float = 1.0) -> None:
    if scale <= 0.02:
        return
    if abs(scale - 1) > 0.01:
        img = img.resize((max(1, round(img.width * scale)), max(1, round(img.height * scale))), Image.BILINEAR)
    frame.paste(img, (round(cx - img.width / 2), round(cy - img.height / 2)), img)


class StickScene:
    """Frame source for one stickman scene (same interface as KenBurns / cards)."""

    POP_AT = 0.25  # props pop in after the cut
    POP_GAP = 0.2
    POP_LEN = 0.35

    def __init__(self, spec: StickSpec, size: tuple[int, int], duration: float, seed: int = 0,
                 thumbnail: bool = False):
        self.spec, self.size, self.duration = spec, size, max(duration, 0.1)
        w, h = size
        self.landscape = w > h
        self.u = (h * 0.068) if self.landscape else (w * 0.098)  # figure unit in px
        if spec.label:  # make room for the label above
            self.u *= 0.86
        # Ground line: just above the captions (Shorts) / clear of the subtitles (long videos).
        self.ground = h * (0.72 if self.landscape else 0.525)
        if thumbnail:  # the thumbnail's big title sits in the middle: a bigger figure stands below it
            self.u = h * (0.1 if self.landscape else 0.062)
            self.ground = h * (0.97 if self.landscape else 0.86)
        self.top_safe = h * (0.1 if self.landscape else 0.075)  # clear of the corner logo
        self.phase = (seed * 0.37) % 1.0
        friend = spec.second == "friend"
        # The main figure turns to face a friend, unless its pose belongs to the scenery (desk, bed, a chase).
        self.mirrored = friend and spec.pose not in ("sit_desk", "sleep", "run", "walk", "throw")
        self.cx = w * (0.6 if friend else 0.5)
        self.friend_cx = w * (0.36 if self.landscape else 0.27)
        if self.landscape and not friend:
            self.cx = w * 0.5
        self.chaser = next((p for p in spec.props if p["place"] == "chase"), None)
        if self.chaser and not friend:  # room behind the figure for whatever is chasing it
            self.cx += 1.3 * self.u
        # the band that holds all line drawing (scaled up SS×), from well above the head to below the ground
        self.y0 = max(0, round(self.ground - 9.5 * self.u))
        self.y1 = min(h, round(self.ground + 0.6 * self.u))
        painted = backdrop(spec.setting, spec.time, size, self.ground, self.u, seed)
        self.painted = painted is not None
        if painted is not None:
            self.paper = painted
        else:
            self.paper = Image.new("RGB", size, PAPER)
            gd = ImageDraw.Draw(self.paper)
            gw = max(2, round(0.06 * self.u))
            gd.line((w * 0.1, self.ground + 0.08 * self.u, w * 0.9, self.ground + 0.08 * self.u), fill=(60, 60, 60),
                    width=gw)
        props = list(spec.props)
        if spec.second in ("friend", "crowd"):  # the sides are taken: side props float above instead
            taken = {p["place"] for p in props}
            for p in props:
                if p["place"] in ("left", "right"):
                    p["place"] = "above" if "above" not in taken else "thought"
                    taken.add(p["place"])
        self.props = props
        self.prop_images = {p["place"]: prop_image(p["icon"], round(self._prop_size(p["place"]))) for p in props}
        self.bed = self._bed_box() if spec.pose == "sleep" else None
        self.label = label_image(spec.label, round(h * 0.088 if self.landscape else w * 0.112)) if spec.label else None
        if self.label is not None and self.label.width > w * 0.92:  # long label: shrink to fit the frame
            k = w * 0.92 / self.label.width
            self.label = self.label.resize((round(self.label.width * k), round(self.label.height * k)), Image.LANCZOS)
        # Holding something up with nothing in hand: the label is the sign being held up.
        self.sign = bool(self.label) and spec.pose == "hold_up" and not any(p["place"] == "hand" for p in props)

    def _prop_size(self, place: str) -> float:
        if self.spec.pose == "sleep" and place in ("hand", "left", "right"):
            return self.u * 1.5
        return self.u * {"hand": 1.4, "above": 1.5, "thought": 1.35, "left": 2.3, "right": 2.3, "chase": 1.8}[place]

    def _pop_at(self, i: int) -> float:
        p = self.props[i]
        if p["place"] == "chase" or (p["place"] == "hand" and self.spec.pose == "throw"):
            return 0.0  # already there when the scene starts
        return self.POP_AT + i * self.POP_GAP

    def events(self) -> list[tuple[float, str]]:
        out = [(self._pop_at(i), "pop") for i, p in enumerate(self.props) if self._pop_at(i) > 0]
        for i, p in enumerate(self.props):
            if p.get("motion") == "shake":  # each burst of ringing
                start = self._pop_at(i)
                out += [(start + k * self.RING_EVERY, "ring") for k in range(4)]
        if self.label:
            out.append((0.1, "pop"))
        return sorted(e for e in out if e[0] < self.duration)

    RING_EVERY = 0.9  # seconds between bursts of ringing (rings for 0.6 s)

    def _talking(self, who: str, t: float) -> float:
        """1.0 when this figure's mouth is open at ``t`` (it is speaking a line), else 0.0."""
        for a, b, w in self.spec.talk:
            if w == who and a <= t <= b:
                return 1.0 if math.sin(2 * math.pi * 6.5 * (t - a)) > -0.3 else 0.0
        return 0.0

    def _main_pose(self, t: float) -> Pose:
        p = pose_at(self.spec.pose, t, self.duration, self.phase)
        if self.spec.talk:  # a screenplay: the mouth moves exactly while this figure's lines play
            p = replace(p, mouth_open=self._talking("main", t))
        return mirror(p) if self.mirrored else p  # faces the friend on the left

    def frame(self, t: float) -> Image.Image:
        w, h = self.size
        u, s = self.u, SS
        frame = self.paper.copy()
        band = (w * s, (self.y1 - self.y0) * s)
        ink = Image.new("L", band, 0)
        d = ImageDraw.Draw(ink)
        paper = Image.new("L", band, 0)  # white insides (faces, bubble, bed) on a painted background
        fl = ImageDraw.Draw(paper)
        to_band = lambda j: {k: ((x) * s, (y - self.y0) * s) for k, (x, y) in j.items()}  # noqa: E731

        if self.spec.second == "crowd":
            grey = Image.new("L", band, 0)
            gdraw = ImageDraw.Draw(grey)
            cu = u * 0.5
            spots = [0.12, 0.24, 0.76, 0.88] if not self.landscape else [0.14, 0.24, 0.34, 0.66, 0.76, 0.86]
            for i, fx in enumerate(spots):
                name = ("celebrate", "wave", "celebrate", "stand", "wave", "celebrate")[i % 6]
                cp = pose_at(name, t, self.duration, self.phase + i * 0.29)
                draw_figure(gdraw, to_band(skeleton(cp, w * fx, self.ground, cu)), cu * s, "big_smile", cp, t + i,
                            fill=fl)
            if self.painted:
                frame.paste(WHITE, (0, self.y0), paper.resize((w, self.y1 - self.y0), Image.BOX))
                paper = Image.new("L", band, 0)
                fl = ImageDraw.Draw(paper)
            crowd = grey.resize((w, self.y1 - self.y0), Image.BOX)
            if self.painted:
                frame.paste(WHITE, (0, self.y0), crowd.filter(ImageFilter.GaussianBlur(max(1.2, u * 0.025))).point(_HALO))
            frame.paste(CROWD_INK, (0, self.y0), crowd)

        main = self._main_pose(t)
        j = self._sleeper(main) if self.bed else skeleton(main, self.cx, self.ground, u)
        self._scenery(d, j, t, fl)
        expression = "sleepy" if self.bed else self.spec.expression
        draw_figure(d, to_band(j), u * s, expression, main, t, self.spec.look, fl)
        if self.bed:
            self._blanket(d, j, t, fl)
        if self.spec.second == "friend":
            fp = pose_at(self.spec.second_pose, t, self.duration, self.phase + 0.5)
            if self.spec.talk:
                fp = replace(fp, mouth_open=self._talking("friend", t))
            fj = skeleton(fp, self.friend_cx, self.ground, u * 0.95)
            draw_figure(d, to_band(fj), u * 0.95 * s, self.spec.second_expression, fp, t + 1.3, self.spec.second_look,
                        fl)
        if self.chaser:
            self._chaser_legs(d, j, t)
        self._thought_bubble(d, j, t, fl)
        lines = ink.resize((w, self.y1 - self.y0), Image.BOX)
        if self.painted:  # white insides, and a soft white edge so black lines read on any colour
            frame.paste(WHITE, (0, self.y0), paper.resize((w, self.y1 - self.y0), Image.BOX))
            halo = lines.filter(ImageFilter.GaussianBlur(max(1.5, u * 0.035))).point(_HALO)
            frame.paste(WHITE, (0, self.y0), halo)
        frame.paste(INK, (0, self.y0), lines)

        fd = ImageDraw.Draw(frame)
        for i, p in enumerate(self.props):
            start = self._pop_at(i)
            k = 1.0 if start == 0 else (t - start) / self.POP_LEN
            if k <= 0:
                continue
            x, y = self._prop_pos(p["place"], j, t)
            img = self.prop_images[p["place"]]
            scale = ease_back(k) if k < 1 else 1.0
            if p["place"] == "hand" and self.spec.pose == "throw" and t > THROW_AT:  # flies off in an arc
                dt = t - THROW_AT
                x, y = x + 5.5 * u * dt, y - 4.5 * u * dt + 7 * u * dt * dt
                scale = max(0.3, 1 - 0.4 * dt)
                if x - img.width / 2 > w or y - img.height > self.size[1]:
                    continue
            ringing = p.get("motion") == "shake" and ((t - start) % self.RING_EVERY) < 0.6 and t >= start
            if ringing:
                x += math.sin(2 * math.pi * 30 * t) * 0.08 * u
            _paste(frame, img, x, y, scale)
            if ringing:
                _ring_marks(fd, x, y, img.width * scale, u)
            if p["place"] == "chase":
                _angry_eyes(fd, x, y, img.width, u)
        if self.label:
            k = ease_out((t - 0.1) / 0.3)
            if k > 0:
                lx, ly = self._label_pos(j)
                _paste(frame, self.label, lx, ly + (1 - k) * 30, 0.85 + 0.15 * k)
        return frame

    def _label_pos(self, j: dict) -> tuple[float, float]:
        """Centred above the figure and its props (or held up as a sign), below the corner logo.
        A thought bubble makes way for the label (see _bubble_box)."""
        u, lh = self.u, self.label.height
        if self.sign:
            x, y = self._hand(j)
            return x, y - lh * 0.45
        top = j["head"][1] - HEAD_R * u
        for place in ("above", "hand"):
            if place in self.prop_images:
                _, py = self._prop_pos(place, j, 2.0)
                top = min(top, py - self.prop_images[place].height / 2)
        if self.spec.pose in ("hold_up", "wave", "celebrate", "shocked", "dance"):
            top = min(top, j["lhand"][1], j["rhand"][1])
        y = min(top - lh / 2 - 0.15 * u, self.ground - 7.6 * u)
        return self.size[0] / 2, max(self.top_safe + lh / 2, y)

    # ----- props and scenery -----
    def _hand(self, j: dict) -> tuple[float, float]:
        if self.spec.pose in ("hold_up", "carry"):  # both hands hold it
            return (j["lhand"][0] + j["rhand"][0]) / 2, (j["lhand"][1] + j["rhand"][1]) / 2
        key = "lhand" if self.mirrored else "rhand"  # a mirrored figure gestures with its left hand
        return j[key]

    def _prop_pos(self, place: str, j: dict, t: float) -> tuple[float, float]:
        u = self.u
        bob = math.sin(2 * math.pi * (t / 1.6 + self.phase)) * 0.08 * u
        hx, hy = j["head"]
        if place == "hand":
            x, y = self._hand(j)
            if self.spec.pose == "sit_desk":
                return self._desk(j)[0], self._desk(j)[1] - 0.75 * u
            if self.spec.pose == "hold_up":
                return x, y - 0.75 * u
            if self.spec.pose == "carry":
                return x, y + 0.1 * u
            side = -1 if self.mirrored else 1
            return x + side * 0.25 * u, y - 0.55 * u
        if place == "above":
            if (self.label and not self.sign) or "thought" in self.prop_images:  # busy above: beside the head
                return hx + self._free_side() * 1.75 * u, hy - 0.5 * u + bob
            return hx, hy - (HEAD_R + 1.15) * u + bob
        if place == "thought":
            bx, by, _, _ = self._bubble_box(j)
            return bx, by + bob * 0.5
        if place == "chase":
            return self._chaser_pos(j, t)
        if self.bed:  # in bed: things sit on the blanket by the feet
            return self.bed[2] - 1.0 * u, self.bed[1] - 1.45 * u + bob * 0.3
        side = -1 if place == "left" else 1
        return self.cx + side * 2.9 * u, self.ground - 1.15 * u + bob * 0.3

    def _free_side(self) -> int:
        """The side of the head with less going on: -1 left, 1 right."""
        friend = self.spec.second == "friend"  # the friend stands left; the main figure faces and gestures left
        left, right = (3, 0) if friend else (0, 0)
        if self.spec.pose in ("point", "present", "talk", "wave", "think") and not self.mirrored:
            right += 1
        for p in self.props:
            left += p["place"] == "left"
            right += p["place"] in ("right", "thought")  # the thought bubble is always on the right
        return -1 if right > left else 1

    def _bubble_box(self, j: dict) -> tuple[float, float, float, float]:
        hx, hy = j["head"]
        u = self.u
        by, rx, ry = hy - 2.0 * u, 1.25 * u, 1.0 * u
        if self.label and not self.sign:  # keep below the label, moving further out to clear the head
            _, ly = self._label_pos(j)
            by = max(by, ly + self.label.height / 2 + ry + 0.15 * u)
        out = 2.0 * u + max(0.0, by - (hy - 2.0 * u))
        bx = min(max(hx + out, 1.5 * u), self.size[0] - 1.5 * u)  # right: the friend stands on the left
        return bx, by, rx, ry

    def _thought_bubble(self, d: ImageDraw.ImageDraw, j: dict, t: float, fl: ImageDraw.ImageDraw) -> None:
        order = [i for i, p in enumerate(self.props) if p["place"] == "thought"]
        if not order or t < self.POP_AT + order[0] * self.POP_GAP:  # appears together with its icon
            return
        s, u = SS, self.u
        bx, by, rx, ry = self._bubble_box(j)
        oy = self.y0
        width = max(1, round(0.09 * u * s))
        box = ((bx - rx) * s, (by - ry - oy) * s, (bx + rx) * s, (by + ry - oy) * s)
        d.ellipse(box, outline=255, width=width)
        fl.ellipse(box, fill=255)
        hx, hy = j["head"]
        for k, r in ((0.35, 0.16), (0.62, 0.11)):  # little circles trailing to the head
            cx = hx + (bx - hx) * k
            cy = hy - HEAD_R * u + (by + ry - (hy - HEAD_R * u)) * k
            box = ((cx - r * u) * s, (cy - r * u - oy) * s, (cx + r * u) * s, (cy + r * u - oy) * s)
            d.ellipse(box, outline=255, width=width)
            fl.ellipse(box, fill=255)

    # ----- sleeping -----
    def _bed_box(self) -> tuple[float, float, float, float]:
        """(left, top, right, ground) of the bed, centred in the frame."""
        u = self.u
        return self.cx - 3.6 * u, self.ground - 1.25 * u, self.cx + 3.4 * u, self.ground

    def _sleeper(self, p: Pose) -> dict:
        """The standing skeleton turned to lie on the bed, head on the pillow (left)."""
        u = self.u
        x0, top, _, _ = self.bed
        j = skeleton(replace(p, x=0.0, jump=0.0), 0.0, 0.0, u)
        hip = j["hip"]
        out = {}
        for k, (x, y) in j.items():  # rotate 90° counter-clockwise around the hip: the head goes left
            dx, dy = x - hip[0], y - hip[1]
            out[k] = (dy, -dx)
        head = out["head"]
        ox, oy = x0 + 1.1 * u - head[0], top - 0.32 * u - out["hip"][1]
        return {k: (x + ox, y + oy) for k, (x, y) in out.items()}

    def _blanket(self, d: ImageDraw.ImageDraw, j: dict, t: float, fl: ImageDraw.ImageDraw) -> None:
        s, u, oy = SS, self.u, self.y0
        _, top, x1, _ = self.bed
        bx0 = j["hip"][0] - 1.1 * u
        lift = 0.04 * u * math.sin(2 * math.pi * t / 3.0)  # breathing
        poly = [(bx0, top), (bx0 + 0.2 * u, top - 0.62 * u - lift), (x1 - 0.35 * u, top - 0.55 * u - lift),
                (x1 - 0.15 * u, top)]
        pts = [(x * s, (y - oy) * s) for x, y in poly]
        d.polygon(pts, fill=0)  # covers the body
        fl.polygon(pts, fill=255)
        d.line(pts, fill=255, width=max(1, round(0.13 * u * s)), joint="curve")
        # Zzz rising from the sleeper
        hx, hy = j["head"]
        for k in range(3):
            age = (t + k * 0.8) % 2.4 / 2.4
            size = (0.28 + 0.3 * age) * u
            zx, zy = hx + (0.6 + 0.9 * age) * u, hy - (1.0 + 1.6 * age) * u
            z = [(zx, zy), (zx + size, zy), (zx, zy + size), (zx + size, zy + size)]
            d.line([(x * s, (y - oy) * s) for x, y in z], fill=255, width=max(1, round(0.08 * u * s)), joint="curve")

    # ----- a prop chasing the figure on little legs -----
    def _chaser_pos(self, j: dict, t: float) -> tuple[float, float]:
        u = self.u
        hop = abs(math.sin(2 * math.pi * t / 0.36)) * 0.28 * u
        x = j["hip"][0] - 3.1 * u + math.sin(2 * math.pi * t / 1.7) * 0.25 * u
        return x, self.ground - 1.35 * u - hop

    def _chaser_legs(self, d: ImageDraw.ImageDraw, j: dict, t: float) -> None:
        s, u, oy = SS, self.u, self.y0
        x, y = self._chaser_pos(j, t)
        bottom = y + self._prop_size("chase") * 0.36
        swing = math.sin(2 * math.pi * t / 0.36) * 0.45 * u
        for side in (-1, 1):
            hip = (x + side * 0.25 * u, bottom)
            foot = (x + side * 0.25 * u + side * swing, self.ground)
            knee = ((hip[0] + foot[0]) / 2 + 0.2 * u, (hip[1] + foot[1]) / 2)
            _stroke(d, [(p[0] * s, (p[1] - oy) * s) for p in (hip, knee, foot)], 0.12 * u * s)

    def _desk(self, j: dict) -> tuple[float, float]:
        """Top centre of the desk in front of a seated figure."""
        x = j["hip"][0] + 2.3 * self.u
        return x, j["rhand"][1] + 0.12 * self.u

    def _scenery(self, d: ImageDraw.ImageDraw, j: dict, t: float, fl: ImageDraw.ImageDraw) -> None:
        s, u, oy = SS, self.u, self.y0
        w = max(1, round(0.13 * u * s))
        line = lambda pts: d.line([(x * s, (y - oy) * s) for x, y in pts], fill=255, width=w, joint="curve")  # noqa: E731
        g = self.ground
        if self.spec.pose == "sit_desk":
            hx, hy = j["hip"]
            line([(hx - 0.5 * u, hy - 1.6 * u), (hx - 0.5 * u, hy + 0.1 * u), (hx + 0.7 * u, hy + 0.1 * u)])  # chair
            line([(hx - 0.4 * u, hy + 0.1 * u), (hx - 0.4 * u, g)])
            line([(hx + 0.6 * u, hy + 0.1 * u), (hx + 0.6 * u, g)])
            dx, dy = self._desk(j)
            line([(dx - 1.3 * u, dy), (dx + 1.3 * u, dy)])  # desk
            line([(dx + 1.1 * u, dy), (dx + 1.1 * u, g)])
            line([(dx - 1.1 * u, dy), (dx - 1.1 * u, g)])
        if self.bed:
            x0, top, x1, g = self.bed
            line([(x0, g), (x0, top - 1.3 * u), (x0 + 0.4 * u, top - 1.3 * u), (x0 + 0.4 * u, top)])  # headboard
            line([(x1, g), (x1, top - 0.7 * u)])  # footboard
            fl.rectangle((x0 * s, (top - oy) * s, x1 * s, (top + 0.45 * u - oy) * s), fill=255)
            line([(x0, top), (x1, top)])  # mattress
            line([(x0, top + 0.45 * u), (x1, top + 0.45 * u)])
            hx, hy = j["head"]  # pillow under the head
            pillow = ((hx - 0.95 * u) * s, (top - 0.55 * u - oy) * s, (hx + 0.85 * u) * s, (top + 0.02 * u - oy) * s)
            fl.ellipse(pillow, fill=255)
            d.ellipse(pillow, outline=255, width=max(1, round(0.1 * u * s)))
        if self.spec.pose == "run" and not self.chaser:
            hx, hy = j["hip"]
            for k, (dy, length) in enumerate(((-1.4, 1.6), (-0.6, 2.1), (0.3, 1.4))):
                shift = ((t * 3 + k * 0.3) % 1.0) * 0.6 * u
                x0 = hx - 1.6 * u - length * u - shift
                d.line(((x0 * s, (hy + dy * u - oy) * s), ((x0 + length * u) * s, (hy + dy * u - oy) * s)),
                       fill=255, width=max(1, round(0.07 * u * s)))
        if self.spec.pose == "wave":  # motion marks next to the waving hand
            x, y = j["rhand"]
            r = 0.5 * u
            for k in (0, 1):
                rr = r + k * 0.25 * u
                d.arc(((x - rr) * s, (y - rr - oy) * s, (x + rr) * s, (y + rr - oy) * s), -60, -10, fill=255,
                      width=max(1, round(0.06 * u * s)))

    def close(self) -> None:
        pass


def _ring_marks(d: ImageDraw.ImageDraw, x: float, y: float, size: float, u: float) -> None:
    """Little curved lines either side of something ringing."""
    w = max(2, round(0.06 * u))
    for k in (0.62, 0.8):
        r = size * k
        d.arc((x - r, y - r, x + r, y + r), 140, 220, fill=INK, width=w)
        d.arc((x - r, y - r, x + r, y + r), -40, 40, fill=INK, width=w)


def _angry_eyes(d: ImageDraw.ImageDraw, x: float, y: float, size: float, u: float) -> None:
    """Googly eyes and angry brows on a prop that has come alive."""
    r = 0.17 * u
    w = max(2, round(0.05 * u))
    for side in (-1, 1):
        ex, ey = x + side * size * 0.17, y - size * 0.02
        d.ellipse((ex - r, ey - r, ex + r, ey + r), fill=(255, 255, 255), outline=INK, width=w)
        d.ellipse((ex + 0.3 * r - 0.45 * r, ey - 0.45 * r, ex + 0.3 * r + 0.45 * r, ey + 0.45 * r), fill=INK)
        d.line((ex - side * 1.1 * r, ey - 1.5 * r, ex + side * 0.9 * r, ey - 1.0 * r), fill=INK, width=w + 2)


def still(spec: StickSpec, size: tuple[int, int], t: float = 1.5, thumbnail: bool = False) -> Image.Image:
    """One finished frame (props popped in); ``thumbnail``: a big figure low in the frame, under the title."""
    return StickScene(spec, size, max(t + 1.0, 3.0), thumbnail=thumbnail).frame(t)
