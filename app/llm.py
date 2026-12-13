import json
import logging
import time

import httpx

from .config import env

log = logging.getLogger(__name__)
URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"


class LLM:
    def __init__(self, model: str):
        self.model = model

    def json(self, prompt: str, retries: int = 4) -> dict:
        body = {
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"responseMimeType": "application/json", "temperature": 0.2},
        }
        headers = {"x-goog-api-key": env("GEMINI_API_KEY")}
        for attempt in range(retries):
            r = httpx.post(URL.format(model=self.model), json=body, headers=headers, timeout=90)
            if r.status_code in (429, 500, 503):
                time.sleep(10 * (attempt + 1))
                continue
            r.raise_for_status()
            parts = r.json()["candidates"][0]["content"]["parts"]
            text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
            return json.loads(text)
        raise RuntimeError("LLM unavailable or rate limited")
