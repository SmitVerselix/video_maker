"""Free stock video search + download: Pexels (primary) and Pixabay (secondary).

Both are free with an API key and need no attribution. We keep the page URL and
author in the video's credits anyway.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import httpx

from app.config import get_settings
from app.services.http import ServiceError, cached_download, make_client, request_with_retry

PEXELS_API = "https://api.pexels.com/v1/videos/search"  # old /videos/ path is being deprecated
PIXABAY_API = "https://pixabay.com/api/videos/"


@dataclass(frozen=True)
class StockClip:
    provider: str  # "pexels" | "pixabay"
    id: str
    url: str  # direct MP4 link
    width: int
    height: int
    duration: float
    page_url: str
    author: str

    @property
    def portrait(self) -> bool:
        return self.height > self.width

    def download(self, client: httpx.Client) -> Path:
        return cached_download(client, self.url, "stock", ".mp4",
                               key=f"{self.provider}-{self.id}-{self.width}x{self.height}",
                               service=f"{self.provider} download", min_bytes=50_000)


def _pick_file(files: list[dict], portrait: bool) -> dict | None:
    """Prefer a file whose short side is 1080–1440 px; avoid 4K (slow download) and tiny files."""
    usable = [f for f in files if f.get("width") and f.get("height") and f.get("link")
              and f.get("file_type", "video/mp4") == "video/mp4"]
    if not usable:
        return None

    def score(f: dict) -> tuple:
        short = min(f["width"], f["height"])
        in_range = 1080 <= short <= 1440
        right_shape = (f["height"] > f["width"]) == portrait
        return (in_range, right_shape, -abs(short - 1080))

    return max(usable, key=score)


class Pexels:
    name = "pexels"

    def __init__(self, api_key: str, client: httpx.Client | None = None):
        self.api_key = api_key
        self.client = client or make_client()

    def search(self, query: str, portrait: bool = True, per_page: int = 15) -> list[StockClip]:
        resp = request_with_retry(
            self.client, "GET", PEXELS_API,
            params={"query": query, "orientation": "portrait" if portrait else "landscape",
                    "size": "medium", "per_page": per_page},
            headers={"Authorization": self.api_key}, service="Pexels search")
        clips = []
        for v in resp.json().get("videos", []):
            f = _pick_file(v.get("video_files", []), portrait)
            if not f:
                continue
            clips.append(StockClip("pexels", str(v["id"]), f["link"], f["width"], f["height"],
                                   float(v.get("duration") or 0), v.get("url", ""),
                                   (v.get("user") or {}).get("name", "")))
        return clips


class Pixabay:
    name = "pixabay"

    def __init__(self, api_key: str, client: httpx.Client | None = None):
        self.api_key = api_key
        self.client = client or make_client()

    def search(self, query: str, portrait: bool = True, per_page: int = 20) -> list[StockClip]:
        resp = request_with_retry(
            self.client, "GET", PIXABAY_API,
            params={"key": self.api_key, "q": query[:100], "per_page": per_page, "safesearch": "true"},
            service="Pixabay search")
        clips = []
        for hit in resp.json().get("hits", []):
            sizes = [dict(s, link=s.get("url")) for s in (hit.get("videos") or {}).values() if s.get("url")]
            f = _pick_file(sizes, portrait)
            if not f:
                continue
            clips.append(StockClip("pixabay", str(hit["id"]), f["link"], f["width"], f["height"],
                                   float(hit.get("duration") or 0), hit.get("pageURL", ""), hit.get("user", "")))
        # Pixabay can't filter by orientation; put the right shape first.
        return sorted(clips, key=lambda c: c.portrait != portrait)


def providers(client: httpx.Client | None = None) -> list[Pexels | Pixabay]:
    """Configured stock providers, best first. Empty if no keys are set."""
    s = get_settings()
    out: list[Pexels | Pixabay] = []
    if s.pexels_api_key:
        out.append(Pexels(s.pexels_api_key, client))
    if s.pixabay_api_key:
        out.append(Pixabay(s.pixabay_api_key, client))
    return out


__all__ = ["Pexels", "Pixabay", "ServiceError", "StockClip", "providers"]
