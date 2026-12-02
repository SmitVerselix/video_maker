"""Cut the timed script into scenes: one visual each, about 2–5 s (fast Shorts pacing)."""

from __future__ import annotations

from dataclasses import asdict, dataclass

from app.pipeline.align import CaptionWord

# (min, target, max) scene length in seconds. Shorter scenes merge into a neighbour; a scene ends at
# a sentence end once it reaches min, at a comma once it reaches target, and at any word at max.
PACING = {
    "short": (1.8, 4.0, 5.5),  # fast cuts for Shorts
    "long": (4.5, 7.0, 10.0),  # calmer for long-form videos: short sentences merge into one scene
}
MIN_SCENE, TARGET_SCENE, MAX_SCENE = PACING["short"]


@dataclass
class Scene:
    id: int
    start: float
    end: float
    text: str

    @property
    def duration(self) -> float:
        return self.end - self.start

    def to_dict(self) -> dict:
        return asdict(self)


def split_scenes(words: list[CaptionWord], total_duration: float, pacing: str = "short") -> list[Scene]:
    min_scene, target_scene, max_scene = PACING[pacing]
    if not words:
        return [Scene(0, 0.0, total_duration, "")]
    chunks: list[list[CaptionWord]] = []
    cur: list[CaptionWord] = []
    for w in words:
        cur.append(w)
        length = w.end - cur[0].start
        if (w.sentence_end and length >= min_scene) or (w.break_after and length >= target_scene) or length >= max_scene:
            chunks.append(cur)
            cur = []
    if cur:
        if chunks and cur[-1].end - cur[0].start < min_scene:
            chunks[-1].extend(cur)
        else:
            chunks.append(cur)

    scenes: list[Scene] = []
    for i, ch in enumerate(chunks):
        start = 0.0 if i == 0 else ch[0].start
        end = chunks[i + 1][0].start if i + 1 < len(chunks) else total_duration
        scenes.append(Scene(i, start, end, " ".join(w.text for w in ch)))
    return scenes
