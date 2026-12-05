"""Turn each scene plan into a concrete visual, falling back until something works.

    upload      → the user's file → free photo → graphic
    photo       → free photo (Openverse CC0/PD) → stock video* → graphic
    stock_video → stock video* → free photo → graphic
    ai_image    → AI image** → free photo → graphic
    graphic     → graphic (always works, offline)
    stickman    → a code-drawn stick-figure scene (always works, offline)

 * only if Pexels/Pixabay keys are set   ** only if AI images per video > 0
"""

from __future__ import annotations

import logging
import random
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path

import httpx

from app.config import get_settings
from app.pipeline.planner import IMAGE_EXTS, VIDEO_EXTS, ScenePlan
from app.pipeline.scenes import Scene
from app.render.graphics import GraphicSpec
from app.services.http import ServiceError, make_client
from app.services.commons import Commons
from app.services.openverse import Openverse
from app.services.pollinations import Pollinations
from app.services.stock import providers

log = logging.getLogger(__name__)


@dataclass
class SceneAsset:
    scene_id: int
    kind: str  # "video" | "image" | "graphic" | "stickman"
    path: str | None
    graphic: GraphicSpec
    source: str  # "upload", "openverse", "pexels", "pixabay", "pollinations", "graphic"
    credit: str = ""  # where the media came from
    note: str = ""  # why a fallback was used
    clip_start: float | None = None  # for video uploads used in several scenes: where in the clip this scene starts
    stick: dict = field(default_factory=dict)  # StickSpec of a "stickman" scene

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
                 photos: Openverse | None = None, people: Commons | None = None):
        self.size = size
        self.portrait = size[1] > size[0]
        self.client = client or make_client(timeout=120.0)
        self.stock = providers(self.client) if stock is None else stock
        self.ai = ai or Pollinations(self.client)
        self.ai_budget = get_settings().ai_images_per_video if ai_budget is None else ai_budget
        self.photos = photos or Openverse(self.client)
        self.people = people or Commons(self.client)
        self._people_cache: dict[str, list] = {}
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

    def _person_photo(self, plan: ScenePlan) -> SceneAsset | None:
        """A no-credit photo of the person the scene is about (Wikimedia Commons), if one exists.
        A person's photos may repeat across scenes (there are usually only a few)."""
        if not plan.person:
            return None
        with self._lock:
            cached = self._people_cache.get(plan.person.casefold())
        if cached is None:
            try:
                cached = self.people.search_person(plan.person)
            except ServiceError:
                cached = []
            with self._lock:
                self._people_cache[plan.person.casefold()] = cached
        if not cached:
            return None
        with self._lock:
            fresh = [p for p in cached if f"commons:{p.id}" not in self._used] or cached
            photo = fresh[0]
            self._used.add(f"commons:{photo.id}")
        try:
            path = photo.download(self.client)
        except ServiceError:
            return None
        credit = f"{photo.title} ({photo.license}, Wikimedia Commons): {photo.landing_url}"
        return SceneAsset(plan.scene_id, "image", str(path), plan.graphic, "wikimedia", credit, f"photo of {plan.person}")

    def _photo(self, plan: ScenePlan, scene: Scene) -> SceneAsset:
        if (person := self._person_photo(plan)) is not None:
            return person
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

    def _stickman(self, plan: ScenePlan, scene: Scene) -> SceneAsset:
        return SceneAsset(plan.scene_id, "stickman", None, plan.graphic, "stickman", stick=plan.stick)

    # ----- resolution -----
    CHAINS = {
        "upload": ["upload", "photo", "graphic"],
        "photo": ["photo", "stock", "graphic"],
        "stock_video": ["stock", "photo", "graphic"],
        "ai_image": ["ai", "photo", "graphic"],
        "graphic": ["graphic"],
        "stickman": ["stickman"],
    }

    def resolve(self, plan: ScenePlan, scene: Scene) -> SceneAsset:
        steps = {"upload": self._upload, "photo": self._photo, "stock": self._stock, "ai": self._ai,
                 "graphic": self._graphic, "stickman": self._stickman}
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
            assets = list(pool.map(work, plans))
        self._limit_person_repeats(plans, assets, scenes)
        _assign_clip_moments(assets, scenes)
        return assets

    MAX_PERSON_PHOTO_USES = 2

    def _limit_person_repeats(self, plans: list[ScenePlan], assets: list[SceneAsset], scenes: list[Scene]) -> None:
        """Only a few free photos exist per person. Use each at most twice and never in back-to-back
        visual scenes; those scenes get a regular library photo (or their graphic) instead."""
        by_id = {s.id: s for s in scenes}
        order = sorted(range(len(assets)), key=lambda i: by_id[assets[i].scene_id].start)
        uses: dict[str, int] = {}
        previous_path = None
        for i in order:
            a = assets[i]
            if a.source == "wikimedia" and a.path:
                uses[a.path] = uses.get(a.path, 0) + 1
                if uses[a.path] > self.MAX_PERSON_PHOTO_USES or a.path == previous_path:
                    uses[a.path] -= 1
                    plan = replace(plans[i], person="")
                    assets[i] = self.resolve(plan, by_id[a.scene_id])
                    assets[i].note = "; ".join(filter(None, ["photo of the person already used", assets[i].note]))
            if assets[i].kind != "graphic":
                previous_path = assets[i].path


CLIP_GAP = 1.0  # seconds skipped between moments taken from the same clip


def _assign_clip_moments(assets: list[SceneAsset], scenes: list[Scene]) -> None:
    """When one uploaded clip serves several scenes, give each scene the next part of the clip,
    in story order, so the same moment never repeats (until the clip runs out and wraps around)."""
    from app.media import media_duration

    by_id = {s.id: s for s in scenes}
    cursor: dict[str, float] = {}
    lengths: dict[str, float] = {}
    uses: dict[str, int] = {}
    for a in assets:
        if a.kind == "video" and a.source == "upload" and a.path:
            uses[a.path] = uses.get(a.path, 0) + 1
    for a in sorted(assets, key=lambda x: by_id[x.scene_id].start):
        if a.kind != "video" or a.source != "upload" or not a.path or uses.get(a.path, 0) < 2:
            continue
        if a.path not in lengths:
            try:
                lengths[a.path] = media_duration(Path(a.path))
            except RuntimeError:
                lengths[a.path] = 0.0
        length, need = lengths[a.path], by_id[a.scene_id].duration
        start = cursor.get(a.path, 0.0)
        if length and start + need > length:
            start = 0.0  # ran out of new footage: wrap around
        a.clip_start = round(start, 2)
        cursor[a.path] = start + need + CLIP_GAP

