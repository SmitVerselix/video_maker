"""Frame sources for scenes: streamed video clips and slowly zooming still images."""

from __future__ import annotations

import hashlib
import subprocess
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageOps

from app.config import DATA_DIR
from app.media import ffmpeg_exe, media_duration


def video_thumbnail(path: Path, at: float = 1.0) -> Path:
    """Grab one frame of a video as a JPEG (cached)."""
    key = hashlib.sha1(f"{path.resolve()}|{path.stat().st_mtime}|{at}".encode()).hexdigest()[:16]
    out = DATA_DIR / "cache" / "thumbs" / f"{key}.jpg"
    if out.exists():
        return out
    out.parent.mkdir(parents=True, exist_ok=True)
    for seek in (at, 0.0):
        subprocess.run([ffmpeg_exe(), "-y", "-loglevel", "error", "-ss", f"{seek}", "-i", str(path),
                        "-frames:v", "1", "-q:v", "3", str(out)], capture_output=True)
        if out.exists():
            return out
    raise RuntimeError(f"could not read a frame from {path.name}")


class ClipReader:
    """Decode a video clip with FFmpeg, scaled and cropped to fill ``size``, looping if it is too short."""

    def __init__(self, path: Path, size: tuple[int, int], fps: int, duration: float, start_at: float = 0.0,
                 clip_start: float | None = None):
        """``start_at``: seconds into the scene to begin from (a render segment may start mid-scene).
        ``clip_start``: where in the clip the scene begins (a clip reused across scenes); default: auto."""
        self.size = size
        self.frame_bytes = size[0] * size[1] * 3
        w, h = size
        try:
            clip_len = media_duration(path)
        except RuntimeError:
            clip_len = 0.0
        # Skip a little of the start (stock clips often open on a static or fading frame)
        if clip_start is not None:
            offset = clip_start
        else:
            offset = min(1.0, clip_len * 0.1) if clip_len > duration + 1.0 else 0.0
        seek = offset + max(0.0, start_at)
        if clip_len > 0:
            seek %= clip_len  # the clip loops when the scene is longer than it
        remaining = max(0.5, duration - start_at)
        vf = f"scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},setsar=1,fps={fps}"
        cmd = [ffmpeg_exe(), "-loglevel", "error", "-stream_loop", "-1", "-ss", f"{seek:.3f}", "-i", str(path),
               "-t", f"{remaining + 1.0:.2f}", "-an", "-vf", vf, "-f", "rawvideo", "-pix_fmt", "rgb24", "-"]
        self.proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=self.frame_bytes * 2)
        self.last: Image.Image | None = None

    def frame(self, _t: float) -> Image.Image:
        assert self.proc.stdout is not None
        data = self.proc.stdout.read(self.frame_bytes)
        if len(data) == self.frame_bytes:
            self.last = Image.frombytes("RGB", self.size, data)
        if self.last is None:
            self.last = Image.new("RGB", self.size, (8, 6, 12))  # unreadable clip: dark frame
        return self.last

    def close(self) -> None:
        if self.proc.poll() is None:
            self.proc.kill()
        self.proc.wait()
        if self.proc.stdout:
            self.proc.stdout.close()


GRADE_MAX_BRIGHTNESS = 100  # average luminance (0–255) photos are brought down to


def brand_grade(img: Image.Image) -> Image.Image:
    """Make library photos fit the dark VOIDRUSH look: tame bright photos, add a faint purple tint.
    Applied once per photo (not per frame), so it costs nothing while rendering."""
    from PIL import ImageEnhance, ImageStat

    from app.brand import color

    mean = ImageStat.Stat(img.convert("L")).mean[0]
    if mean > GRADE_MAX_BRIGHTNESS:
        img = ImageEnhance.Brightness(img).enhance(GRADE_MAX_BRIGHTNESS / mean)
    img = ImageEnhance.Color(img).enhance(0.9)
    img = ImageEnhance.Contrast(img).enhance(1.08)
    tint = Image.new("RGB", img.size, color("bg_bottom")[:3])
    return Image.blend(img, tint, 0.14)


class KenBurns:
    """A still image that slowly zooms (and drifts) over the scene."""

    ZOOM = 0.12

    def __init__(self, path: Path, size: tuple[int, int], duration: float, seed: int = 0, grade: bool = False):
        self.size = size
        self.duration = max(duration, 0.1)
        w, h = size
        big = (round(w * (1 + self.ZOOM)), round(h * (1 + self.ZOOM)))
        with Image.open(path) as im:
            im = ImageOps.exif_transpose(im).convert("RGB")
            self.image = ImageOps.fit(im, big, Image.LANCZOS)
        if grade:
            self.image = brand_grade(self.image)
        self.zoom_in = seed % 2 == 0
        self.pan = ((seed * 37) % 3 - 1) * 0.5  # -0.5, 0 or 0.5 of the spare width

    def frame(self, t: float) -> Image.Image:
        w, h = self.size
        p = min(max(t / self.duration, 0.0), 1.0)
        p = p * p * (3 - 2 * p)  # smoothstep
        z = (self.ZOOM * p) if self.zoom_in else (self.ZOOM * (1 - p))
        cw = min(w * (1 + self.ZOOM - z), self.image.width)
        ch = min(h * (1 + self.ZOOM - z), self.image.height)
        spare_w, spare_h = self.image.width - cw, self.image.height - ch
        x = spare_w / 2 + self.pan * spare_w / 2 * (p - 0.5) * 2
        x = min(max(x, 0.0), spare_w)
        y = max(spare_h / 2, 0.0)
        box = (x, y, x + cw, y + ch)
        return self.image.resize(self.size, Image.BILINEAR, box=box)

    def close(self) -> None:
        pass


class FramedPhoto:
    """A wide photo shown whole: rounded card with a purple glow over a blurred, darkened copy of itself.

    Cropping a landscape photo to 9:16 would throw away two-thirds of it, so wide photos
    get this layout instead. The card sits in the upper half, clear of the captions.
    """

    ZOOM = 0.08
    MARGIN = 50
    CENTER_Y = 640
    RADIUS = 36

    def __init__(self, path: Path, size: tuple[int, int], duration: float, seed: int = 0, grade: bool = False):
        from app.brand import color

        self.size = size
        self.duration = max(duration, 0.1)
        w, h = size
        with Image.open(path) as im:
            im = ImageOps.exif_transpose(im).convert("RGB")
        if grade:
            im = brand_grade(im)
        aspect = im.width / im.height
        if h > w:  # portrait frame: full-width card in the upper half (captions sit below)
            fw = w - 2 * self.MARGIN
            fh = min(round(fw / aspect), round(h * 0.52))
            cx, cy = w / 2, self.CENTER_Y * h / 1920
        else:  # landscape frame (tall photo): full-height card, centred, a little above the subtitles
            fh = round(h * 0.78)
            fw = min(round(fh * aspect), w - 2 * self.MARGIN)
            cx, cy = w / 2, h * 0.45
        self.fg_size = (fw, fh)
        # Source big enough to zoom into without upscaling artefacts
        self.src = ImageOps.fit(im, (round(fw * (1 + self.ZOOM)), round(fh * (1 + self.ZOOM))), Image.LANCZOS)
        self.zoom_in = seed % 2 == 0

        small = ImageOps.fit(im, (w // 8, h // 8), Image.BILINEAR).filter(ImageFilter.GaussianBlur(6))
        bg = small.resize(size, Image.BILINEAR)
        bg = Image.blend(bg, Image.new("RGB", size, (0, 0, 0)), 0.55)
        self.x = round(cx - fw / 2)
        self.y = round(cy - fh / 2)
        glow = Image.new("L", size, 0)
        ImageDraw.Draw(glow).rounded_rectangle((self.x - 6, self.y - 6, self.x + fw + 6, self.y + fh + 6),
                                               radius=self.RADIUS + 6, fill=200)
        glow = glow.filter(ImageFilter.GaussianBlur(22))
        bg.paste(color("glow_1")[:3], (0, 0), glow)
        self.bg = bg
        self.mask = Image.new("L", self.fg_size, 0)
        ImageDraw.Draw(self.mask).rounded_rectangle((0, 0, fw - 1, fh - 1), radius=self.RADIUS, fill=255)

    def frame(self, t: float) -> Image.Image:
        p = min(max(t / self.duration, 0.0), 1.0)
        p = p * p * (3 - 2 * p)
        z = self.ZOOM * (p if self.zoom_in else 1 - p)
        sw, sh = self.src.size
        cw, ch = sw / (1 + z), sh / (1 + z)
        box = ((sw - cw) / 2, (sh - ch) / 2, (sw + cw) / 2, (sh + ch) / 2)
        fg = self.src.resize(self.fg_size, Image.BILINEAR, box=box)
        frame = self.bg.copy()
        frame.paste(fg, (self.x, self.y), self.mask)
        return frame

    def close(self) -> None:
        pass


def photo_source(path: Path, size: tuple[int, int], duration: float, seed: int = 0,
                 grade: bool = False) -> KenBurns | FramedPhoto:
    """Photos close to the frame's shape fill it with a slow zoom; very different shapes (a wide photo in
    a Short, a tall photo in a long video) are shown whole in a framed card instead of being cropped.
    ``grade`` applies the brand colour grade (for library photos, not the user's own media)."""
    with Image.open(path) as im:
        im = ImageOps.exif_transpose(im)
        aspect = im.width / im.height
    target = size[0] / size[1]
    mismatch = max(aspect / target, target / aspect)
    cls = FramedPhoto if mismatch > 1.35 else KenBurns
    return cls(path, size, duration, seed, grade=grade)
