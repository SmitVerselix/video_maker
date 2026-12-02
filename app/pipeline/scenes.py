"""Cut the timed script into scenes: one visual each, about 2–5 s (fast Shorts pacing)."""

from __future__ import annotations

from dataclasses import asdict, dataclass

from app.pipeline.align import CaptionWord

MIN_SCENE = 1.8  # seconds; shorter scenes merge into a neighbour
TARGET_SCENE = 4.0  # end a scene at a comma once it is this long
MAX_SCENE = 5.5  # end a scene at any word once it is this long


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


def split_scenes(words: list[CaptionWord], total_duration: float) -> list[Scene]:
    if not words:
        return [Scene(0, 0.0, total_duration, "")]
    chunks: list[list[CaptionWord]] = []
    cur: list[CaptionWord] = []
    for w in words:
        cur.append(w)
        length = w.end - cur[0].start
        if (w.sentence_end and length >= MIN_SCENE) or (w.break_after and length >= TARGET_SCENE) or length >= MAX_SCENE:
            chunks.append(cur)
            cur = []
    if cur:
        if chunks and cur[-1].end - cur[0].start < MIN_SCENE:
            chunks[-1].extend(cur)
        else:
            chunks.append(cur)

    scenes: list[Scene] = []
    for i, ch in enumerate(chunks):
        start = 0.0 if i == 0 else ch[0].start
        end = chunks[i + 1][0].start if i + 1 < len(chunks) else total_duration
        scenes.append(Scene(i, start, end, " ".join(w.text for w in ch)))
    return scenes
