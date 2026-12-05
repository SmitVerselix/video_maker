"""The visual track: plays each scene's clip / image / graphic in turn, in portrait or landscape."""

from __future__ import annotations

from pathlib import Path

from PIL import Image

from app.brand import theme
from app.pipeline.scenes import Scene
from app.pipeline.visuals import SceneAsset
from app.render.background import MotionBackdrop
from app.render.graphics import Card, make_card
from app.render.media_frames import ClipReader, photo_source
from app.render.stickman import StickScene, StickSpec

CARD_DESIGN = (1080, 1920)  # graphic cards are designed for this canvas
CARD_SHIFT = 190  # landscape: design rows 190..1270 fill the 1080-px frame, so card content (design y ≈ 200–1000)
                  # ends around y 700-800 and stays clear of the subtitles at the bottom


def _shade_mask(size: tuple[int, int]) -> Image.Image:
    """How much to darken each row: a little overall, more behind the captions/subtitles (readability)."""
    w, h = size
    if h > w:
        center = theme()["captions"]["center_y"] * h / 1920
        spread, base, extra = h * 0.22, 0.18, 0.32
    else:  # subtitles sit at the bottom of a landscape frame
        center = h - theme().get("subtitles", {}).get("bottom_margin", 70) - 50
        spread, base, extra = h * 0.25, 0.12, 0.30
    col = Image.new("L", (1, h))
    for y in range(h):
        d = abs(y - center) / spread
        band = max(0.0, 1 - d * d)  # smooth bump around the text line
        col.putpixel((0, y), round(255 * (base + extra * band)))
    return col.resize(size)


class LandscapeCard:
    """Shows a portrait-designed graphic card in the centre of a 16:9 frame, over a landscape backdrop."""

    def __init__(self, card: Card, size: tuple[int, int], backdrop: MotionBackdrop):
        self.card, self.size, self.backdrop = card, size, backdrop
        self.canvas = Image.new("RGB", CARD_DESIGN)
        self.x = (size[0] - CARD_DESIGN[0]) // 2

    def events(self):
        return self.card.events()

    def frame(self, t: float) -> Image.Image:
        w, h = self.size
        frame = self.backdrop.frame(t + 3.0)
        self.canvas.paste(frame.crop((self.x, 0, self.x + CARD_DESIGN[0], h)), (0, CARD_SHIFT))
        self.card.draw(self.canvas, t)
        frame.paste(self.canvas.crop((0, CARD_SHIFT, CARD_DESIGN[0], CARD_SHIFT + h)), (self.x, 0))
        return frame

    def close(self) -> None:
        pass


class SceneTrack:
    def __init__(self, scenes: list[Scene], assets: list[SceneAsset], size: tuple[int, int], fps: int):
        self.scenes = scenes
        self.assets = {a.scene_id: a for a in assets}
        self.size = size
        self.fps = fps
        self.landscape = size[0] > size[1]
        self.backdrop = MotionBackdrop(size)
        self.card_backdrop = MotionBackdrop(CARD_DESIGN) if self.landscape else self.backdrop
        self.shade = _shade_mask(size)
        self.black = Image.new("RGB", size, (0, 0, 0))
        self._index = -1
        self._source = None
        self._cards: dict[int, object] = {}  # graphic cards / stickman scenes built early (sound-effect timing)

    def _card(self, scene: Scene):
        if scene.id not in self._cards:
            graphic = self.assets[scene.id].graphic
            if self.landscape:
                card = make_card(graphic, CARD_DESIGN, self.card_backdrop, scene.duration)
                self._cards[scene.id] = LandscapeCard(card, self.size, self.backdrop)
            else:
                self._cards[scene.id] = make_card(graphic, self.size, self.backdrop, scene.duration)
        return self._cards[scene.id]

    def _stick(self, scene: Scene) -> StickScene:
        if scene.id not in self._cards:
            spec = StickSpec.from_dict(self.assets[scene.id].stick)
            self._cards[scene.id] = StickScene(spec, self.size, scene.duration, seed=scene.id)
        return self._cards[scene.id]

    def graphic_events(self) -> list[tuple[float, str]]:
        """Sound-effect moments from all graphic and stickman scenes, in content time."""
        out = []
        for scene in self.scenes:
            kind = self.assets[scene.id].kind
            if kind in ("graphic", "stickman"):
                source = self._card(scene) if kind == "graphic" else self._stick(scene)
                out += [(scene.start + t, k) for t, k in source.events() if t < scene.duration]
        return out

    def _open(self, i: int, t_local: float = 0.0):
        scene = self.scenes[i]
        asset = self.assets[scene.id]
        if asset.kind == "stickman":
            return self._stick(scene)
        if asset.kind == "video" and asset.path:
            return ClipReader(Path(asset.path), self.size, self.fps, scene.duration, start_at=t_local,
                              clip_start=asset.clip_start)
        if asset.kind == "image" and asset.path:
            try:
                return photo_source(Path(asset.path), self.size, scene.duration, seed=scene.id,
                                    grade=asset.source != "upload")
            except OSError:  # unreadable file: show the scene's graphic instead
                pass
        return self._card(scene)

    def frame(self, t: float) -> Image.Image:
        i = self._index if self._index >= 0 and t >= self.scenes[self._index].start else 0
        while i + 1 < len(self.scenes) and t >= self.scenes[i + 1].start:
            i += 1
        if i != self._index:
            self.close()
            self._index = i
            self._source = self._open(i, max(0.0, t - self.scenes[i].start))
        scene = self.scenes[i]
        frame = self._source.frame(t - scene.start)
        if self.assets[scene.id].kind not in ("graphic", "stickman"):  # drawings stay as drawn
            frame = Image.composite(self.black, frame, self.shade)  # new image; safe to draw captions on
        return frame

    def close(self) -> None:
        if self._source is not None:
            self._source.close()
            self._source = None
