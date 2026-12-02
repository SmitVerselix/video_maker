"""Free photos from Openverse (no API key): CC0 / public-domain only, so no credit is required.

Only curated stock-photo sources are searched. Anyone can upload to Flickr and label it
"public domain", including game screenshots and logos, so Flickr is left out. Wikimedia is
left out too: much of it is photos of named real people. Icons, logos,
diagrams and vector files are filtered out too: we want real photographs.
Anonymous limits: 100 requests/minute, 1000/day (plenty for daily videos).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

import httpx
from PIL import Image

from app.services.http import ServiceError, cached_download, make_client, request_with_retry

API = "https://api.openverse.org/v1/images/"
SOURCES = "rawpixel,stocksnap,wordpress"
SOURCE_RANK = {"rawpixel": 0, "stocksnap": 0, "wordpress": 1}
LICENSES = "cc0,pdm"
MIN_SIDE = 700
_SKIP_TITLE = re.compile(r"\b(icon|logo|svg|diagram|chart|graph|map|flag|screenshot|download|clip ?art|vector|"
                         r"illustration|drawing|template|mockup|png|font|symbol|emblem|coat of arms|text|lettering|typography|quote|"
                         r"poster|sign|banner|label|sticker|meme)s?\b", re.I)
_IMAGE_URL = re.compile(r"\.(jpe?g|png|webp)(\?|$)", re.I)


@dataclass(frozen=True)
class Photo:
    id: str
    url: str
    width: int
    height: int
    title: str
    source: str
    license: str
    landing_url: str

    def download(self, client: httpx.Client) -> Path:
        path = cached_download(client, self.url, "photos", ".img", key=f"openverse-{self.id}",
                               service="photo download", min_bytes=10_000)
        try:
            with Image.open(path) as im:
                im.verify()
        except Exception as e:  # noqa: BLE001 - any decode problem means "not usable"
            path.unlink(missing_ok=True)
            raise ServiceError(f"photo {self.id} is not a readable image") from e
        return path


def _usable(item: dict) -> bool:
    w, h = item.get("width") or 0, item.get("height") or 0
    url = item.get("url") or ""
    rawpixel = item.get("source") == "rawpixel"  # rawpixel URLs carry no file extension
    return (
        item.get("license") in ("cc0", "pdm")
        and min(w, h) >= MIN_SIDE
        and (rawpixel or bool(_IMAGE_URL.search(url)))
        and not _SKIP_TITLE.search(item.get("title") or "")
        and not item.get("mature")
    )


class Openverse:
    name = "openverse"

    def __init__(self, client: httpx.Client | None = None):
        self.client = client or make_client()

    def search(self, query: str, portrait: bool = True, page_size: int = 20) -> list[Photo]:
        resp = request_with_retry(
            self.client, "GET", API,
            params={"q": query[:200], "license": LICENSES, "source": SOURCES, "page_size": page_size,
                    "mature": "false"},
            service="Openverse search")
        items = [x for x in resp.json().get("results", []) if _usable(x)]

        def score(x: dict) -> tuple:
            right_shape = (x["height"] > x["width"]) == portrait
            return (SOURCE_RANK.get(x.get("source"), 3), not right_shape)

        items.sort(key=score)
        return [Photo(str(x["id"]), x["url"], x["width"], x["height"], x.get("title") or "", x.get("source", ""),
                      x["license"], x.get("foreign_landing_url") or "") for x in items]
