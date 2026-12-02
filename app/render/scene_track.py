"""The visual track: plays each scene's clip / image / graphic in turn."""

from __future__ import annotations

from pathlib import Path

from PIL import Image

from app.brand import theme
from app.pipeline.scenes import Scene
from app.pipeline.visuals import SceneAsset
from app.render.background import MotionBackdrop
from app.render.graphics import make_card
from app.render.media_frames import ClipReader, photo_source


def _shade_mask(size: tuple[int, int]) -> Image.Image:
    """How much to darken each row: a little overall, more behind the captions (readability)."""
    w, h = size
    center = theme()["captions"]["center_y"] * h / 1920
    col = Image.new("L", (1, h))
    for y in range(h):
        d = abs(y - center) / (h * 0.22)
        band = max(0.0, 1 - d * d)  # smooth bump around the caption line
        col.putpixel((0, y), round(255 * (0.18 + 0.32 * band)))
    return col.resize(size)


class SceneTrack:
    def __init__(self, scenes: list[Scene], assets: list[SceneAsset], size: tuple[int, int], fps: int):
        self.scenes = scenes
        self.assets = {a.scene_id: a for a in assets}
        self.size = size
        self.fps = fps
        self.backdrop = MotionBackdrop(size)
        self.shade = _shade_mask(size)
        self.black = Image.new("RGB", size, (0, 0, 0))
        self._index = -1
        self._source = None
        self._cards: dict[int, object] = {}  # graphic cards built early (for sound-effect timing), reused

    def _card(self, scene: Scene):
        if scene.id not in self._cards:
            self._cards[scene.id] = make_card(self.assets[scene.id].graphic, self.size, self.backdrop, scene.duration)
        return self._cards[scene.id]

    def graphic_events(self) -> list[tuple[float, str]]:
        """Sound-effect moments from all graphic scenes, in content time."""
        out = []
        for scene in self.scenes:
            if self.assets[scene.id].kind == "graphic":
                out += [(scene.start + t, kind) for t, kind in self._card(scene).events() if t < scene.duration]
        return out

    def _open(self, i: int):
        scene = self.scenes[i]
        asset = self.assets[scene.id]
        if asset.kind == "video" and asset.path:
            return ClipReader(Path(asset.path), self.size, self.fps, scene.duration)
        if asset.kind == "image" and asset.path:
            try:
                return photo_source(Path(asset.path), self.size, scene.duration, seed=scene.id,
                                    grade=asset.source != "upload")
            except OSError:  # unreadable file: show the scene's graphic instead
                pass
        return self._card(scene)

    def frame(self, t: float) -> Image.Image:
        i = self._index if self._index >= 0 else 0
        while i + 1 < len(self.scenes) and t >= self.scenes[i + 1].start:
            i += 1
        if i != self._index:
            self.close()
            self._index = i
            self._source = self._open(i)
        scene = self.scenes[i]
        frame = self._source.frame(t - scene.start)
        if self.assets[scene.id].kind != "graphic":
            frame = Image.composite(self.black, frame, self.shade)  # new image; safe to draw captions on
        return frame

    def close(self) -> None:
        if self._source is not None:
            self._source.close()
            self._source = None
