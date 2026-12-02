"""Free AI images from Pollinations (runs online, so no GPU is needed).

Without an API key the free tier allows 1 image every ~45 s per IP, so requests
are queued one at a time and spaced out. An optional POLLINATIONS_API_KEY in
.env removes the wait. Free images are smaller than requested and carry a small
logo in the bottom-right corner, so we crop the bottom strip off.
"""

from __future__ import annotations

import hashlib
import re
import threading
import time
from pathlib import Path
from urllib.parse import quote

import httpx
from PIL import Image

from app.config import get_settings
from app.services.http import CACHE_DIR, ServiceError, make_client, request_with_retry

BASE_URL = "https://image.pollinations.ai/prompt/"
WATERMARK_CROP = 0.06  # fraction of height removed from the bottom
FREE_SPACING = 46.0  # seconds between keyless requests
MAX_WAIT = 100.0  # give up (→ fallback visual) rather than wait longer than this


class Pollinations:
    name = "pollinations"
    # Shared by all instances: the limit is per IP, not per client.
    _lock = threading.Lock()
    _next_allowed = 0.0

    def __init__(self, client: httpx.Client | None = None, api_key: str | None = None):
        self.client = client or make_client(timeout=120.0)
        self.api_key = get_settings().pollinations_api_key if api_key is None else api_key

    @property
    def keyless(self) -> bool:
        return not self.api_key

    def generate(self, prompt: str, size: tuple[int, int], seed: int = 1) -> Path:
        """Generate (or reuse a cached) image for ``prompt``; returns a cleaned JPEG path."""
        w, h = size
        key = hashlib.sha1(f"{prompt}|{w}x{h}|{seed}".encode()).hexdigest()[:20]
        out = CACHE_DIR / "ai" / f"{key}.jpg"
        if out.exists():
            return out
        with Pollinations._lock:  # one request at a time
            resp = self._request(prompt, w, h, seed)
        return self._save(resp, out)

    def _request(self, prompt: str, w: int, h: int, seed: int) -> httpx.Response:
        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        url = BASE_URL + quote(prompt[:500], safe="")
        params = {"width": w, "height": h, "seed": seed, "nologo": "true"}
        for _ in range(2):
            if self.keyless:
                wait = Pollinations._next_allowed - time.monotonic()
                if wait > MAX_WAIT:
                    raise ServiceError(f"Pollinations free limit: next image allowed in {wait:.0f}s")
                if wait > 0:
                    time.sleep(wait)
            try:
                resp = request_with_retry(self.client, "GET", url, params=params, headers=headers,
                                          service="Pollinations", attempts=2, backoff=4.0)
            except ServiceError as e:
                retry = re.search(r"Retry after (\d+)\s*s", str(e))
                if "402" in str(e) and retry:  # free limit hit (e.g. another app on this IP)
                    Pollinations._next_allowed = time.monotonic() + int(retry.group(1)) + 1
                    continue
                raise
            finally:
                if self.keyless:
                    Pollinations._next_allowed = max(Pollinations._next_allowed, time.monotonic() + FREE_SPACING)
            return resp
        raise ServiceError("Pollinations free limit reached")

    @staticmethod
    def _save(resp: httpx.Response, out: Path) -> Path:
        if not resp.headers.get("content-type", "").startswith("image/"):
            raise ServiceError(f"Pollinations returned {resp.headers.get('content-type')} instead of an image")
        out.parent.mkdir(parents=True, exist_ok=True)
        raw = out.with_suffix(".raw")
        raw.write_bytes(resp.content)
        try:
            with Image.open(raw) as im:
                im = im.convert("RGB")
                if im.width < 256 or im.height < 256:
                    raise ServiceError(f"Pollinations image too small ({im.width}x{im.height})")
                im.crop((0, 0, im.width, round(im.height * (1 - WATERMARK_CROP)))).save(out, "JPEG", quality=92)
        except OSError as e:
            raise ServiceError(f"Pollinations returned an unreadable image: {e}") from e
        finally:
            raw.unlink(missing_ok=True)
        return out
