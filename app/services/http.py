"""Shared HTTP helpers: one client, retries with backoff, cached downloads."""

from __future__ import annotations

import hashlib
import threading
import time
from pathlib import Path

import httpx

from app.config import DATA_DIR

CACHE_DIR = DATA_DIR / "cache"
USER_AGENT = "voidrush-video-maker/0.1"
RETRY_STATUS = {429, 500, 502, 503, 504}


class ServiceError(RuntimeError):
    """A web service failed. The message is safe to show the user (no keys)."""


def make_client(timeout: float = 60.0) -> httpx.Client:
    return httpx.Client(timeout=httpx.Timeout(timeout, connect=15.0), follow_redirects=True,
                        headers={"User-Agent": USER_AGENT})


def request_with_retry(
    client: httpx.Client,
    method: str,
    url: str,
    *,
    attempts: int = 3,
    backoff: float = 2.0,
    service: str = "service",
    retry_timeouts: bool = True,
    **kwargs,
) -> httpx.Response:
    """Send a request, retrying network errors and 429/5xx responses.
    ``retry_timeouts=False``: give up at once on a timeout (the caller has a faster fallback)."""
    last: str = ""
    for attempt in range(attempts):
        try:
            resp = client.request(method, url, **kwargs)
        except httpx.TimeoutException as e:
            last = f"{type(e).__name__}: {e}"
            if not retry_timeouts:
                break
        except httpx.HTTPError as e:
            last = f"{type(e).__name__}: {e}"
        else:
            if resp.status_code < 400:
                return resp
            last = f"HTTP {resp.status_code}: {resp.text[:300]}"
            if resp.status_code not in RETRY_STATUS:
                break
            retry_after = resp.headers.get("retry-after")
            if retry_after and retry_after.isdigit():
                time.sleep(min(float(retry_after), 30.0))
                continue
        if attempt + 1 < attempts:
            time.sleep(backoff * (2**attempt))
    raise ServiceError(f"{service} request failed: {last}")


def cached_download(
    client: httpx.Client,
    url: str,
    folder: str,
    suffix: str,
    key: str | None = None,
    service: str = "download",
    min_bytes: int = 1024,
) -> Path:
    """Download ``url`` once into data/cache/<folder>/; later calls reuse the file."""
    name = (key or hashlib.sha1(url.encode()).hexdigest()[:20]) + suffix
    path = CACHE_DIR / folder / name
    with _path_lock(path):  # two scenes may want the same file at the same moment
        if path.exists() and path.stat().st_size >= min_bytes:
            return path
        return _download(client, url, path, service, min_bytes)


_locks: dict[str, threading.Lock] = {}
_locks_guard = threading.Lock()


def _path_lock(path: Path) -> threading.Lock:
    with _locks_guard:
        return _locks.setdefault(str(path), threading.Lock())


def _download(client: httpx.Client, url: str, path: Path, service: str, min_bytes: int) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".part")
    last = ""
    for attempt in range(3):
        try:
            with client.stream("GET", url) as resp:
                if resp.status_code >= 400:
                    last = f"HTTP {resp.status_code}"
                    if resp.status_code not in RETRY_STATUS:
                        break
                else:
                    with tmp.open("wb") as f:
                        for chunk in resp.iter_bytes(1 << 16):
                            f.write(chunk)
                    if tmp.stat().st_size < min_bytes:
                        last = f"file too small ({tmp.stat().st_size} bytes)"
                    else:
                        tmp.replace(path)
                        return path
        except httpx.HTTPError as e:
            last = f"{type(e).__name__}: {e}"
        time.sleep(2.0 * (2**attempt))
    tmp.unlink(missing_ok=True)
    raise ServiceError(f"{service} failed: {last}")
