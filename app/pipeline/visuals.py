"""Turn each scene plan into a concrete visual, falling back until something works.

    upload      → the user's file → stock → AI image → graphic
    stock_video → stock (Pexels, then Pixabay) → AI image → graphic
    ai_image    → AI image (Pollinations) → stock → graphic
    graphic     → graphic (always works, offline)
"""

from __future__ import annotations

import logging
import random
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from pathlib import Path

import httpx

from app.config import get_settings
from app.pipeline.planner import IMAGE_EXTS, VIDEO_EXTS, ScenePlan
from app.pipeline.scenes import Scene
from app.services.http import ServiceError, make_client
from app.services.pollinations import Pollinations
from app.services.stock import providers

log = logging.getLogger(__name__)


@dataclass
class SceneAsset:
    scene_id: int
    kind: str  # "video" | "image" | "graphic"
    path: str | None
    headline: str
    source: str  # "upload", "pexels", "pixabay", "pollinations", "graphic"
    credit: str = ""  # e.g. "Video by Jane Doe on Pexels: https://..."
    note: str = ""  # why a fallback was used

    def to_dict(self) -> dict:
        return asdict(self)


class VisualResolver:
    def __init__(self, size: tuple[int, int], seed: int = 0, client: httpx.Client | None = None,
                 stock=None, ai: Pollinations | None = None, ai_budget: int | None = None):
        self.size = size
        self.portrait = size[1] > size[0]
        self.client = client or make_client(timeout=120.0)
        self.stock = providers(self.client) if stock is None else stock
        self.ai = ai or Pollinations(self.client)
        self.ai_budget = get_settings().ai_images_per_video if ai_budget is None else ai_budget
        self.seed = seed
        self._used: set[str] = set()
        self._ai_used = 0
        self._lock = threading.Lock()

    # ----- sources -----
    def _upload(self, plan: ScenePlan) -> SceneAsset:
        path = Path(plan.upload or "")
        ext = path.suffix.lower()
        if not path.is_file() or ext not in IMAGE_EXTS | VIDEO_EXTS:
            raise ServiceError(f"upload {path.name!r} is missing or not an image/video")
        kind = "video" if ext in VIDEO_EXTS else "image"
        return SceneAsset(plan.scene_id, kind, str(path), plan.headline, "upload")

    def _stock(self, plan: ScenePlan, scene: Scene) -> SceneAsset:
        if not self.stock:
            raise ServiceError("no stock API keys set")
        words = plan.stock_query.split()
        queries = [plan.stock_query] + ([" ".join(words[:2])] if len(words) > 2 else []) + ([words[0]] if len(words) > 1 else [])
        errors = []
        for query in queries:
            for provider in self.stock:
                try:
                    clips = provider.search(query, portrait=self.portrait)
                except ServiceError as e:
                    errors.append(str(e))
                    continue
                with self._lock:
                    fresh = [c for c in clips if f"{c.provider}:{c.id}" not in self._used]
                    if not fresh:
                        continue
                    long_enough = [c for c in fresh if c.duration >= scene.duration] or fresh
                    rng = random.Random(self.seed * 1000 + plan.scene_id)
                    clip = rng.choice(long_enough[:4])
                    self._used.add(f"{clip.provider}:{clip.id}")
                path = clip.download(self.client)
                credit = f"Video by {clip.author or 'unknown'} on {clip.provider.title()}: {clip.page_url}"
                note = "" if query == plan.stock_query else f"searched '{query}'"
                return SceneAsset(plan.scene_id, "video", str(path), plan.headline, clip.provider, credit, note)
        raise ServiceError("no stock footage found for " + repr(plan.stock_query) + (f" ({errors[-1]})" if errors else ""))

    def _ai(self, plan: ScenePlan) -> SceneAsset:
        with self._lock:
            if self._ai_used >= self.ai_budget:
                raise ServiceError(f"AI image limit reached ({self.ai_budget} per video)")
            self._ai_used += 1
        try:
            path = self.ai.generate(plan.image_prompt, self.size, seed=self.seed + plan.scene_id)
        except Exception:
            with self._lock:
                self._ai_used -= 1
            raise
        return SceneAsset(plan.scene_id, "image", str(path), plan.headline, "pollinations")

    def _graphic(self, plan: ScenePlan) -> SceneAsset:
        return SceneAsset(plan.scene_id, "graphic", None, plan.headline, "graphic")

    # ----- resolution -----
    def resolve(self, plan: ScenePlan, scene: Scene) -> SceneAsset:
        chains = {
            "upload": ["upload", "stock", "ai", "graphic"],
            "stock_video": ["stock", "ai", "graphic"],
            "ai_image": ["ai", "stock", "graphic"],
            "graphic": ["graphic"],
        }
        failures = []
        for step in chains.get(plan.visual, ["stock", "ai", "graphic"]):
            try:
                if step == "upload":
                    asset = self._upload(plan)
                elif step == "stock":
                    asset = self._stock(plan, scene)
                elif step == "ai":
                    asset = self._ai(plan)
                else:
                    asset = self._graphic(plan)
            except (ServiceError, OSError, httpx.HTTPError) as e:
                failures.append(f"{step}: {e}")
                continue
            if failures:
                asset.note = "; ".join(filter(None, [asset.note, "fallback after " + " | ".join(failures)]))
            return asset
        raise AssertionError("graphic fallback cannot fail")

    def resolve_all(self, plans: list[ScenePlan], scenes: list[Scene], on_progress=None) -> list[SceneAsset]:
        by_id = {s.id: s for s in scenes}
        done = 0
        lock = threading.Lock()

        def work(plan: ScenePlan) -> SceneAsset:
            nonlocal done
            asset = self.resolve(plan, by_id[plan.scene_id])
            with lock:
                done += 1
                if on_progress:
                    on_progress(done / len(plans))
            return asset

        with ThreadPoolExecutor(max_workers=4) as pool:
            return list(pool.map(work, plans))
