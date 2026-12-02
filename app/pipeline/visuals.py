"""Turn each scene plan into a concrete visual, falling back until something works.

    upload      → the user's file → free photo → graphic
    photo       → free photo (Openverse CC0/PD) → stock video* → graphic
    stock_video → stock video* → free photo → graphic
    ai_image    → AI image** → free photo → graphic
    graphic     → graphic (always works, offline)

 * only if Pexels/Pixabay keys are set   ** only if AI images per video > 0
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
from app.render.graphics import GraphicSpec
from app.services.http import ServiceError, make_client
from app.services.openverse import Openverse
from app.services.pollinations import Pollinations
from app.services.stock import providers

log = logging.getLogger(__name__)


@dataclass
class SceneAsset:
    scene_id: int
    kind: str  # "video" | "image" | "graphic"
    path: str | None
    graphic: GraphicSpec
    source: str  # "upload", "openverse", "pexels", "pixabay", "pollinations", "graphic"
    credit: str = ""  # where the media came from
    note: str = ""  # why a fallback was used

    @property
    def headline(self) -> str:
        return self.graphic.headline

    def to_dict(self) -> dict:
        d = asdict(self)
        d["graphic"] = self.graphic.to_dict()
        return d


class VisualResolver:
    def __init__(self, size: tuple[int, int], seed: int = 0, client: httpx.Client | None = None,
                 stock=None, ai: Pollinations | None = None, ai_budget: int | None = None,
                 photos: Openverse | None = None):
        self.size = size
        self.portrait = size[1] > size[0]
        self.client = client or make_client(timeout=120.0)
        self.stock = providers(self.client) if stock is None else stock
        self.ai = ai or Pollinations(self.client)
        self.ai_budget = get_settings().ai_images_per_video if ai_budget is None else ai_budget
        self.photos = photos or Openverse(self.client)
        self.seed = seed
        self._used: set[str] = set()
        self._ai_used = 0
        self._lock = threading.Lock()

    # ----- sources -----
    def _upload(self, plan: ScenePlan, scene: Scene) -> SceneAsset:
        path = Path(plan.upload or "")
        ext = path.suffix.lower()
        if not path.is_file() or ext not in IMAGE_EXTS | VIDEO_EXTS:
            raise ServiceError(f"upload {path.name!r} is missing or not an image/video")
        kind = "video" if ext in VIDEO_EXTS else "image"
        return SceneAsset(plan.scene_id, kind, str(path), plan.graphic, "upload")

    def _queries(self, query: str) -> list[str]:
        words = query.split()
        out = [query]
        if len(words) > 2:
            out.append(" ".join(words[:2]))
        if len(words) > 1:
            out.append(words[-1])  # the head noun is usually last ("concert crowd" → "crowd")
        return list(dict.fromkeys(q for q in out if q))

    def _pick(self, items: list, key, scene_id: int):
        """Choose an unused result (randomly among the top few, reproducibly per script)."""
        with self._lock:
            fresh = [x for x in items if key(x) not in self._used]
            if not fresh:
                return None
            choice = random.Random(self.seed * 1000 + scene_id).choice(fresh[:4])
            self._used.add(key(choice))
            return choice

    def _photo(self, plan: ScenePlan, scene: Scene) -> SceneAsset:
        errors = []
        for query in self._queries(plan.search_query):
            try:
                found = self.photos.search(query, portrait=self.portrait)
            except ServiceError as e:
                errors.append(str(e))
                continue
            photo = self._pick(found, lambda p: f"openverse:{p.id}", plan.scene_id)
            if photo is None:
                continue
            try:
                path = photo.download(self.client)
            except ServiceError as e:
                errors.append(str(e))
                continue
            note = "" if query == plan.search_query else f"searched '{query}'"
            credit = f"{photo.title or 'Photo'} ({photo.license.upper()}, {photo.source}): {photo.landing_url}"
            return SceneAsset(plan.scene_id, "image", str(path), plan.graphic, "openverse", credit, note)
        raise ServiceError(f"no free photo found for {plan.search_query!r}" + (f" ({errors[-1]})" if errors else ""))

    def _stock(self, plan: ScenePlan, scene: Scene) -> SceneAsset:
        if not self.stock:
            raise ServiceError("no stock video keys set")
        errors = []
        for query in self._queries(plan.search_query):
            for provider in self.stock:
                try:
                    clips = provider.search(query, portrait=self.portrait)
                except ServiceError as e:
                    errors.append(str(e))
                    continue
                long_enough = [c for c in clips if c.duration >= scene.duration] or clips
                clip = self._pick(long_enough, lambda c: f"{c.provider}:{c.id}", plan.scene_id)
                if clip is None:
                    continue
                path = clip.download(self.client)
                credit = f"Video by {clip.author or 'unknown'} on {clip.provider.title()}: {clip.page_url}"
                note = "" if query == plan.search_query else f"searched '{query}'"
                return SceneAsset(plan.scene_id, "video", str(path), plan.graphic, clip.provider, credit, note)
        raise ServiceError(f"no stock footage found for {plan.search_query!r}" + (f" ({errors[-1]})" if errors else ""))

    def _ai(self, plan: ScenePlan, scene: Scene) -> SceneAsset:
        with self._lock:
            if self._ai_used >= self.ai_budget:
                raise ServiceError("AI images are off" if self.ai_budget == 0
                                   else f"AI image limit reached ({self.ai_budget} per video)")
            self._ai_used += 1
        try:
            path = self.ai.generate(plan.image_prompt, self.size, seed=self.seed + plan.scene_id)
        except Exception:
            with self._lock:
                self._ai_used -= 1
            raise
        return SceneAsset(plan.scene_id, "image", str(path), plan.graphic, "pollinations")

    def _graphic(self, plan: ScenePlan, scene: Scene) -> SceneAsset:
        return SceneAsset(plan.scene_id, "graphic", None, plan.graphic, "graphic")

    # ----- resolution -----
    CHAINS = {
        "upload": ["upload", "photo", "graphic"],
        "photo": ["photo", "stock", "graphic"],
        "stock_video": ["stock", "photo", "graphic"],
        "ai_image": ["ai", "photo", "graphic"],
        "graphic": ["graphic"],
    }

    def resolve(self, plan: ScenePlan, scene: Scene) -> SceneAsset:
        steps = {"upload": self._upload, "photo": self._photo, "stock": self._stock, "ai": self._ai,
                 "graphic": self._graphic}
        failures = []
        for step in self.CHAINS.get(plan.visual, ["photo", "graphic"]):
            if step == "stock" and not self.stock:
                continue  # not configured: skip silently
            try:
                asset = steps[step](plan, scene)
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

