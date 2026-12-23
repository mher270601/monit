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

    def json(self, prompt: str, retries: int = 2) -> dict:
        body = {
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"responseMimeType": "application/json", "temperature": 0.2},
        }
        headers = {"x-goog-api-key": env("GEMINI_API_KEY")}
        last = ""
        for model in [self.model] + [m for m in self.FALLBACKS if m != self.model]:
            for attempt in range(retries):
                quota_day = datetime.now(ZoneInfo("America/Los_Angeles")).date().isoformat()
                if not reserve_llm_request(quota_day, self.max_requests_per_day):
                    raise DailyQuotaExceeded(
                        f"Daily Gemini request budget of {self.max_requests_per_day} attempts exhausted"
                    )
                try:
                    r = httpx.post(URL.format(model=model), json=body, headers=headers, timeout=60)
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
