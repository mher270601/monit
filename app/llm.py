import base64
import binascii
import json
import logging
import time
from datetime import datetime
from zoneinfo import ZoneInfo

import httpx

from .config import env
from .db import reserve_llm_request

log = logging.getLogger(__name__)
URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
INTERACTIONS_URL = "https://generativelanguage.googleapis.com/v1beta/interactions"
INTERACTIONS_REVISION = "2026-05-20"


class DailyQuotaExceeded(RuntimeError):
    """Raised when the app's per-day Gemini request budget is exhausted."""


class LLM:
    # Tried in order when the primary model is out of daily quota or overloaded.
    FALLBACKS = ["gemini-3.5-flash", "gemini-flash-latest"]

    def __init__(self, model: str, max_requests_per_day: int = 400):
        if max_requests_per_day < 1:
            raise ValueError("max_requests_per_day must be positive")
        self.model = model
        self.max_requests_per_day = max_requests_per_day

    def _post(self, url: str, body: dict, timeout: int, extra_headers: dict | None = None):
        quota_day = datetime.now(ZoneInfo("America/Los_Angeles")).date().isoformat()
        if not reserve_llm_request(quota_day, self.max_requests_per_day):
            raise DailyQuotaExceeded(
                f"Daily Gemini request budget of {self.max_requests_per_day} attempts exhausted"
            )
        headers = {"x-goog-api-key": env("GEMINI_API_KEY")}
        if extra_headers:
            headers.update(extra_headers)
        return httpx.post(url, json=body, headers=headers, timeout=timeout)

    def json(self, prompt: str, retries: int = 2) -> dict:
        body = {
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"responseMimeType": "application/json", "temperature": 0.2},
        }
        last = ""
        for model in [self.model] + [m for m in self.FALLBACKS if m != self.model]:
            for attempt in range(retries):
                try:
                    r = self._post(URL.format(model=model), body, timeout=60)
                except httpx.HTTPError as e:
                    last = f"{model}: {type(e).__name__}"
                    continue
                if r.status_code in (429, 500, 503):
                    last = f"{model}: HTTP {r.status_code}"
                    if r.status_code == 429 and "per day" in r.text.lower():
                        break  # daily quota gone, go to next model
                    time.sleep(5 * (attempt + 1))
                    continue
                r.raise_for_status()
                parts = r.json()["candidates"][0]["content"]["parts"]
                text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
                return json.loads(text)
        raise RuntimeError(f"LLM unavailable or rate limited ({last})")

    def generate_image(self, prompt: str, model: str) -> bytes:
        body = {
            "model": model,
            "input": prompt,
            "response_format": {
                "type": "image",
                "mime_type": "image/png",
                "aspect_ratio": "1:1",
                "image_size": "1K",
            },
        }
        response = self._post(
            INTERACTIONS_URL,
            body,
            timeout=300,
            extra_headers={"Api-Revision": INTERACTIONS_REVISION},
        )
        response.raise_for_status()
        payload = response.json()
        for step in payload.get("steps", []):
            if step.get("type") != "model_output":
                continue
            for content in step.get("content", []):
                if content.get("type") == "image" and content.get("data"):
                    return self._decode_image(content["data"])
        interaction = payload.get("interaction", payload)
        output = interaction.get("output_image") or {}
        if output.get("data"):
            return self._decode_image(output["data"])
        raise RuntimeError("Gemini returned no image output.")

    @staticmethod
    def _decode_image(encoded: str) -> bytes:
        try:
            data = base64.b64decode(encoded, validate=True)
        except (ValueError, binascii.Error) as e:
            raise RuntimeError("Gemini returned invalid image data.") from e
        if not data:
            raise RuntimeError("Gemini returned an empty image.")
        return data
