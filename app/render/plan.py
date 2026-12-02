"""Everything needed to draw any frame of a video, as plain data.

A RenderPlan can be sent to other processes (it pickles), and each process builds its
own Drawer from it. That's what lets parallel rendering split a video into segments.
"""

from __future__ import annotations

from dataclasses import dataclass

from PIL import Image

from app.pipeline.align import CaptionWord
from app.pipeline.captions import CaptionRenderer, group_words
from app.pipeline.scenes import Scene
from app.pipeline.subtitles import SubtitleRenderer, group_subtitles
from app.pipeline.visuals import SceneAsset
from app.render.background import MotionBackdrop
from app.render.branding import IntroSting, OutroCTA, ProgressBar, Watermark
from app.render.scene_track import SceneTrack


@dataclass
class RenderPlan:
    size: tuple[int, int]
    fps: int
    intro_len: float
    duration: float  # the narrated part
    outro_len: float
    long_form: bool
    scenes: list[Scene]
    assets: list[SceneAsset]
    caption_words: list[CaptionWord]
    watermark: bool = True
    progress_bar: bool = True

    @property
    def total(self) -> float:
        return self.intro_len + self.duration + self.outro_len

    @property
    def total_frames(self) -> int:
        return max(1, round(self.total * self.fps))


class Drawer:
    """Draws frame ``t`` of a plan: intro → scenes + captions/subtitles → outro, with watermark and progress bar.
    Works for any ``t`` in any order, so a segment can start in the middle of the video."""

    def __init__(self, plan: RenderPlan):
        self.plan = plan
        size = plan.size
        self.track = SceneTrack(plan.scenes, plan.assets, size, plan.fps)
        if plan.long_form:
            self.captions = SubtitleRenderer(group_subtitles(plan.caption_words, size[0]), size)
        else:
            self.captions = CaptionRenderer(group_words(plan.caption_words), size)
        backdrop = MotionBackdrop(size)
        self.intro = IntroSting(size, backdrop, plan.intro_len) if plan.intro_len else None
        self.outro = OutroCTA(size, backdrop, plan.outro_len) if plan.outro_len else None
        self.watermark = Watermark(size) if plan.watermark else None
        self.progress = ProgressBar(size, plan.total) if plan.progress_bar else None

    def __call__(self, t: float) -> Image.Image:
        p = self.plan
        tc = t - p.intro_len
        if self.intro and t < p.intro_len:
            frame = self.intro.frame(t)
        elif self.outro and tc >= p.duration:
            frame = self.outro.frame(tc - p.duration)
        else:
            frame = self.track.frame(tc)
            self.captions.draw(frame, tc)
            if self.watermark:
                self.watermark.draw(frame)
        if self.progress:
            self.progress.draw(frame, t)
        return frame

    def close(self) -> None:
        self.track.close()
