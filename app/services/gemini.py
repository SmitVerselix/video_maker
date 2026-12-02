"""Google Gemini (free tier) over REST: JSON-structured answers, optional images.

Model choice: the model list can't be trusted on the free tier. Listed models may
hang, be overloaded (503) or be closed to new users (404). So we send a tiny test
request to each candidate in parallel and use the best one that actually answers
(full Flash before Flash-Lite, newest first). The pick is cached for a day. If it
fails later, calls move on to the next candidate. GEMINI_MODEL, if set, is tried first.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

import httpx

from app.config import DATA_DIR, get_settings
from app.services.http import ServiceError, make_client, request_with_retry

log = logging.getLogger(__name__)

API = "https://generativelanguage.googleapis.com/v1beta"
_MODEL_NAME = re.compile(r"^models/gemini-(\d+(?:\.\d+)?)-flash(-lite)?$")  # stable names only
_ALIASES = ["models/gemini-flash-latest", "models/gemini-flash-lite-latest"]
MAX_CANDIDATES = 8
PROBE_TIMEOUT = 12.0
CALL_TIMEOUT = 40.0  # working models answer in seconds; a hang moves on to the backup model
CACHE_FILE = DATA_DIR / "gemini_model.json"
CACHE_TTL = 24 * 3600

_PROBE_SCHEMA = {"type": "OBJECT", "properties": {"ok": {"type": "BOOLEAN"}}, "required": ["ok"]}


@dataclass
class GeminiImage:
    data: bytes
    mime_type: str = "image/jpeg"


def rank_models(names: set[str]) -> list[str]:
    """Usable text models, best first: full Flash before Flash-Lite, newer before older, aliases last."""
    ranked = []
    for n in names:
        if m := _MODEL_NAME.match(n):
            ranked.append((m.group(2) is None, float(m.group(1)), n))
    out = [n.removeprefix("models/") for *_, n in sorted(ranked, reverse=True)]
    out += [a.removeprefix("models/") for a in _ALIASES if a in names]
    return out[:MAX_CANDIDATES]


@dataclass
class Gemini:
    api_key: str
    model: str = ""  # preferred model (GEMINI_MODEL); empty = automatic
    client: httpx.Client = field(default_factory=lambda: make_client(timeout=CALL_TIMEOUT))
    cache_file: Path | None = CACHE_FILE
    _working: list[str] = field(default_factory=list, repr=False)  # models known to answer, best first
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    @classmethod
    def from_settings(cls) -> Gemini | None:
        s = get_settings()
        return cls(api_key=s.gemini_api_key, model=s.gemini_model) if s.gemini_api_key else None

    def _headers(self) -> dict:
        return {"x-goog-api-key": self.api_key}

    # ----- model selection -----
    def _key_id(self) -> str:
        return hashlib.sha256(self.api_key.encode()).hexdigest()[:16]  # identifies the key without storing it

    def _load_cache(self) -> list[str]:
        if not self.cache_file or not self.cache_file.exists():
            return []
        try:
            data = json.loads(self.cache_file.read_text())
        except (OSError, json.JSONDecodeError):
            return []
        fresh = time.time() - data.get("checked", 0) < CACHE_TTL
        same = data.get("key") == self._key_id() and data.get("preferred", "") == self.model
        return data.get("working", []) if fresh and same else []

    def _save_cache(self, working: list[str]) -> None:
        if not self.cache_file:
            return
        self.cache_file.parent.mkdir(parents=True, exist_ok=True)
        self.cache_file.write_text(json.dumps({"key": self._key_id(), "preferred": self.model,
                                               "working": working, "checked": time.time()}))

    def _probe(self, model: str) -> bool:
        try:
            self._call(model, {"contents": [{"role": "user", "parts": [{"text": "Reply with ok=true."}]}],
                               "generationConfig": {"responseMimeType": "application/json",
                                                    "responseSchema": _PROBE_SCHEMA, "temperature": 0}},
                       timeout=PROBE_TIMEOUT, attempts=1)
            return True
        except ServiceError as e:
            log.info("Gemini model %s not usable: %s", model, str(e)[:160])
            return False

    def working_models(self, refresh: bool = False) -> list[str]:
        """Models that answered a test request, best first (cached for a day)."""
        with self._lock:
            if self._working and not refresh:
                return self._working
            if not refresh and (cached := self._load_cache()):
                self._working = cached
                return cached
            resp = request_with_retry(self.client, "GET", f"{API}/models", params={"pageSize": 1000},
                                      headers=self._headers(), service="Gemini model list", attempts=2)
            names = {m["name"] for m in resp.json().get("models", [])
                     if "generateContent" in m.get("supportedGenerationMethods", [])}
            candidates = rank_models(names)
            if self.model:
                candidates = [self.model] + [c for c in candidates if c != self.model]
            if not candidates:
                raise ServiceError("Gemini: this API key has no usable Flash model")
            with ThreadPoolExecutor(max_workers=len(candidates)) as pool:
                ok = list(pool.map(self._probe, candidates))
            working = [m for m, good in zip(candidates, ok) if good]
            if not working:
                raise ServiceError("Gemini: no model answered (they may be overloaded). Try again in a few minutes")
            self._working = working
            self._save_cache(working)
            return working

    def resolve_model(self) -> str:
        return self.working_models()[0]

    # ----- requests -----
    def _call(self, model: str, body: dict, timeout: float = CALL_TIMEOUT, attempts: int = 2) -> dict:
        # Overloaded (503) / rate-limited (429): wait and retry the same model. A timeout moves on
        # to the next model at once, so a hanging model never stalls a video.
        resp = request_with_retry(self.client, "POST", f"{API}/models/{model}:generateContent", json=body,
                                  headers=self._headers(), service=f"Gemini ({model})",
                                  attempts=attempts, backoff=3.0, timeout=timeout, retry_timeouts=False)
        return resp.json()

    def generate_json(
        self,
        prompt: str,
        schema: dict,
        *,
        system: str = "",
        images: list[GeminiImage] | None = None,
        temperature: float = 0.7,
    ) -> dict:
        """Ask for a JSON answer matching ``schema`` (OpenAPI-style subset) and parse it.
        Falls through to the next working model if one fails."""
        parts: list[dict] = [{"text": prompt}]
        for img in images or []:
            parts.append({"inline_data": {"mime_type": img.mime_type, "data": base64.b64encode(img.data).decode()}})
        body: dict = {
            "contents": [{"role": "user", "parts": parts}],
            "generationConfig": {"responseMimeType": "application/json", "responseSchema": schema,
                                 "temperature": temperature},
        }
        if system:
            body["systemInstruction"] = {"parts": [{"text": system}]}

        errors = []
        for model in self.working_models()[:3]:
            try:
                data = self._call(model, body, attempts=3)  # 503/429 retried after 3 s and 6 s
            except ServiceError as e:
                errors.append(str(e)[:200])
                with self._lock:  # move the failing model to the back for this session
                    if model in self._working and len(self._working) > 1:
                        self._working.remove(model)
                        self._working.append(model)
                continue
            return _parse(data)
        raise ServiceError("Gemini failed: " + " | ".join(errors))

    @property
    def model_in_use(self) -> str:
        return self._working[0] if self._working else (self.model or "")


def _parse(data: dict) -> dict:
    try:
        cand = data["candidates"][0]
        text = "".join(p.get("text", "") for p in cand["content"]["parts"] if not p.get("thought"))
    except (KeyError, IndexError) as e:
        reason = data.get("promptFeedback", {}).get("blockReason") or (data.get("candidates") or [{}])[0].get("finishReason")
        raise ServiceError(f"Gemini returned no answer ({reason or e})") from e
    try:
        return json.loads(_strip_fences(text))
    except json.JSONDecodeError as e:
        raise ServiceError(f"Gemini returned invalid JSON: {text[:200]}") from e


def _strip_fences(text: str) -> str:
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
    return text


def load_image(path: Path, max_side: int = 384) -> GeminiImage:
    """Small JPEG of an image file, cheap enough to send to Gemini."""
    from io import BytesIO

    from PIL import Image

    with Image.open(path) as im:
        im = im.convert("RGB")
        im.thumbnail((max_side, max_side))
        buf = BytesIO()
        im.save(buf, "JPEG", quality=80)
    return GeminiImage(buf.getvalue())
