"""Google Gemini (free tier) over REST: JSON-structured answers, optional images.

The model is taken from GEMINI_MODEL, or picked automatically: the newest stable
"gemini-X.Y-flash" model the key can use. Model names change over time, so we
don't hard-code one.
"""

from __future__ import annotations

import base64
import json
import re
import threading
from dataclasses import dataclass, field
from pathlib import Path

import httpx

from app.config import get_settings
from app.services.http import ServiceError, make_client, request_with_retry

API = "https://generativelanguage.googleapis.com/v1beta"
_STABLE_FLASH = re.compile(r"^models/gemini-(\d+(?:\.\d+)?)-flash$")


@dataclass
class GeminiImage:
    data: bytes
    mime_type: str = "image/jpeg"


@dataclass
class Gemini:
    api_key: str
    model: str = ""
    client: httpx.Client = field(default_factory=make_client)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    @classmethod
    def from_settings(cls) -> Gemini | None:
        s = get_settings()
        return cls(api_key=s.gemini_api_key, model=s.gemini_model) if s.gemini_api_key else None

    def _headers(self) -> dict:
        return {"x-goog-api-key": self.api_key}

    def resolve_model(self) -> str:
        with self._lock:
            if self.model:
                return self.model
            resp = request_with_retry(self.client, "GET", f"{API}/models", params={"pageSize": 1000},
                                      headers=self._headers(), service="Gemini model list")
            models = [m for m in resp.json().get("models", [])
                      if "generateContent" in m.get("supportedGenerationMethods", [])]
            names = {m["name"] for m in models}
            stable = sorted(
                ((float(m.group(1)), n) for n in names if (m := _STABLE_FLASH.match(n))), reverse=True)
            if stable:
                chosen = stable[0][1]
            elif "models/gemini-flash-latest" in names:
                chosen = "models/gemini-flash-latest"
            else:
                flash = sorted(n for n in names if "flash" in n and "image" not in n and "tts" not in n)
                if not flash:
                    raise ServiceError("Gemini: no usable 'flash' model is available for this API key")
                chosen = flash[-1]
            self.model = chosen.removeprefix("models/")
            return self.model

    def generate_json(
        self,
        prompt: str,
        schema: dict,
        *,
        system: str = "",
        images: list[GeminiImage] | None = None,
        temperature: float = 0.7,
    ) -> dict:
        """Ask for a JSON answer matching ``schema`` (OpenAPI-style subset) and parse it."""
        parts: list[dict] = [{"text": prompt}]
        for img in images or []:
            parts.append({"inline_data": {"mime_type": img.mime_type, "data": base64.b64encode(img.data).decode()}})
        body: dict = {
            "contents": [{"role": "user", "parts": parts}],
            "generationConfig": {
                "responseMimeType": "application/json",
                "responseSchema": schema,
                "temperature": temperature,
            },
        }
        if system:
            body["systemInstruction"] = {"parts": [{"text": system}]}

        model = self.resolve_model()
        resp = request_with_retry(self.client, "POST", f"{API}/models/{model}:generateContent",
                                  json=body, headers=self._headers(), service=f"Gemini ({model})",
                                  attempts=4, backoff=3.0)
        data = resp.json()
        try:
            cand = data["candidates"][0]
            text = "".join(p.get("text", "") for p in cand["content"]["parts"] if not p.get("thought"))
        except (KeyError, IndexError) as e:
            reason = data.get("promptFeedback", {}).get("blockReason") or data.get("candidates", [{}])[0].get("finishReason")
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
