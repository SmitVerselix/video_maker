"""Photos of named people (creators the script talks about) from Wikimedia Commons, no-credit licences only.

Only CC0 and public-domain files are used, so no credit line is needed. Every result
must have the person's name in its file title, which filters out unrelated people with
similar names and search noise. Logos, charts, screenshots and drawings are skipped, and so
are photos of news incidents (riots, arrests, accidents…), which would misrepresent the
person under unrelated narration.
"""

from __future__ import annotations

import re
import unicodedata

import httpx

from app.services.http import make_client, request_with_retry
from app.services.openverse import Photo

API = "https://commons.wikimedia.org/w/api.php"
USER_AGENT = "voidrush-video-maker/0.1 (personal video tool)"
MIN_SIDE = 500
_SKIP = re.compile(r"\b(logo|signature|icon|emblem|svg|drawing|cartoon|caricature|sticker|banner|map|chart|graph|"
                   r"screenshot|subscriber|comparison|thumbnail)s?\b", re.I)
# Photos of news incidents would misrepresent the person under unrelated narration.
_SENSITIVE = re.compile(r"\b(riot|arrest|arrested|police|crash|accident|protest|court|trial|lawsuit|mugshot|injur\w*|"
                        r"fight|funeral|memorial|scandal)s?\b", re.I)


def _key(text: str) -> str:
    """Letters and digits only, lowercase: "Mr Beast" and "MrBeast" match."""
    text = unicodedata.normalize("NFKD", text).casefold()
    return "".join(ch for ch in text if ch.isalnum())


def no_credit_license(md: dict) -> str | None:
    """'CC0' / 'Public domain' if the file needs no attribution, else None."""
    short = re.sub(r"<[^>]+>", "", (md.get("LicenseShortName") or {}).get("value", "")).strip()
    code = (md.get("License") or {}).get("value", "").strip().lower()
    s = short.lower()
    if code == "cc0" or s.startswith("cc0"):
        return "CC0"
    if code.startswith("pd") or s.startswith("public domain") or s.startswith("pd"):
        return "Public domain"
    return None


class Commons:
    name = "wikimedia"

    def __init__(self, client: httpx.Client | None = None):
        self.client = client or make_client()

    def search_person(self, person: str, limit: int = 20) -> list[Photo]:
        person = person.strip()
        if len(_key(person)) < 3:
            return []
        resp = request_with_retry(
            self.client, "GET", API, service="Wikimedia Commons search",
            headers={"User-Agent": USER_AGENT},
            params={"action": "query", "format": "json", "generator": "search",
                    "gsrsearch": f'"{person}" filetype:bitmap', "gsrnamespace": 6, "gsrlimit": limit,
                    "prop": "imageinfo", "iiprop": "url|size|extmetadata", "iiurlwidth": 1600})
        pages = (resp.json().get("query") or {}).get("pages", {})
        want = _key(person)
        photos: list[tuple[int, Photo]] = []
        for p in pages.values():
            title = p.get("title", "").removeprefix("File:")
            info = (p.get("imageinfo") or [{}])[0]
            md = info.get("extmetadata") or {}
            lic = no_credit_license(md)
            w, h = info.get("width") or 0, info.get("height") or 0
            if not lic or want not in _key(title) or min(w, h) < MIN_SIDE:
                continue
            if _SKIP.search(title) or _SENSITIVE.search(title) or not 0.45 <= w / max(h, 1) <= 2.2:
                continue
            url = info.get("thumburl") or info.get("url")
            if not url or not re.search(r"\.(jpe?g|png|webp)$", url.split("?")[0], re.I):
                continue
            photo = Photo(id=f"commons-{p.get('pageid')}", url=url, width=w, height=h, title=title,
                          source="wikimedia", license=lic, landing_url=info.get("descriptionurl", ""))
            photos.append((p.get("index", 99), photo))
        return [ph for _, ph in sorted(photos, key=lambda x: x[0])]
