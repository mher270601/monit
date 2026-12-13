"""X (Twitter) OAuth 2.0 user-context auth (PKCE) with automatic token refresh.

Run once: python -m app.main x-login
Tokens are stored in DATA_DIR/x_tokens.json and refreshed automatically (refresh tokens rotate).
"""
import base64
import hashlib
import json
import secrets
import threading
import time
from urllib.parse import parse_qs, urlencode, urlparse

import httpx

from .config import DATA_DIR, env

AUTH_URL = "https://x.com/i/oauth2/authorize"
TOKEN_URL = "https://api.x.com/2/oauth2/token"
SCOPES = "tweet.read tweet.write users.read media.write offline.access"
TOKEN_FILE = DATA_DIR / "x_tokens.json"
_lock = threading.Lock()


def _redirect_uri() -> str:
    return env("X_REDIRECT_URI", "http://127.0.0.1:8765/callback")


def _auth():
    return (env("X_CLIENT_ID"), env("X_CLIENT_SECRET"))


def _save(tok: dict):
    tok["expires_at"] = time.time() + int(tok.get("expires_in", 7200))
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    TOKEN_FILE.write_text(json.dumps(tok), encoding="utf-8")


def _wait_for_redirect(timeout: int = 300) -> str | None:
    """Capture the redirect on the local callback port; returns the full redirected URL or None."""
    from http.server import BaseHTTPRequestHandler, HTTPServer

    uri = urlparse(_redirect_uri())
    if uri.hostname not in ("127.0.0.1", "localhost") or not uri.port:
        return None
    got = {}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            query = parse_qs(urlparse(self.path).query)
            ok = "code" in query or "error" in query
            if ok:
                got["url"] = f"{uri.scheme}://{uri.netloc}{self.path}"
            else:
                print(f"(ignored request without code: {self.path})")
            self.send_response(200 if ok else 404)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(b"Authorized. You can close this tab and return to the terminal." if ok else b"Waiting for authorization...")

        def log_message(self, *a):
            pass

    try:
        srv = HTTPServer((uri.hostname, uri.port), Handler)
    except OSError:
        return None
    srv.timeout = timeout
    print(f"Waiting up to {timeout}s for the redirect on {uri.netloc} ...")
    deadline = time.time() + timeout
    while "url" not in got and time.time() < deadline:
        srv.handle_request()
    srv.server_close()
    return got.get("url")


def login():
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    state = secrets.token_urlsafe(16)
    url = AUTH_URL + "?" + urlencode({
        "response_type": "code", "client_id": env("X_CLIENT_ID"), "redirect_uri": _redirect_uri(),
        "scope": SCOPES, "state": state, "code_challenge": challenge, "code_challenge_method": "S256",
    })
    print("1. Open this URL in a browser and authorize the app (use this run's URL only):\n\n" + url + "\n")
    redirected = _wait_for_redirect()
    if not redirected:
        print("Could not capture the redirect automatically (different machine or port busy).")
        print("The browser redirects to a page that may fail to load; that is fine.")
        redirected = input("Paste the full URL from the address bar here: ").strip()
    q = parse_qs(urlparse(redirected).query)
    if "error" in q:
        raise SystemExit(f"X returned an error: {q['error'][0]} {q.get('error_description', [''])[0]}")
    if "code" not in q:
        raise SystemExit(f"No 'code' found in: {redirected[:120]}")
    if q.get("state", [""])[0] != state:
        raise SystemExit("State mismatch: you used a URL/redirect from an older run. Run x-login again and use the new URL.")
    r = httpx.post(TOKEN_URL, auth=_auth(), timeout=30, data={
        "grant_type": "authorization_code", "code": q["code"][0],
        "redirect_uri": _redirect_uri(), "code_verifier": verifier,
    })
    if r.status_code >= 400:
        raise SystemExit(f"Token exchange failed: {r.status_code} {r.text}")
    _save(r.json())
    print(f"Saved tokens to {TOKEN_FILE}")


def get_access_token() -> str:
    with _lock:
        if not TOKEN_FILE.exists():
            raise RuntimeError("X not authorized: run `python -m app.main x-login`")
        tok = json.loads(TOKEN_FILE.read_text(encoding="utf-8"))
        if tok["expires_at"] - time.time() > 120:
            return tok["access_token"]
        r = httpx.post(TOKEN_URL, auth=_auth(), timeout=30,
                       data={"grant_type": "refresh_token", "refresh_token": tok["refresh_token"]})
        r.raise_for_status()
        _save(r.json())
        return r.json()["access_token"]


def post(text: str, image_path: str | None = None) -> str:
    headers = {"Authorization": f"Bearer {get_access_token()}"}
    body = {"text": text}
    if image_path:
        with open(image_path, "rb") as f:
            m = httpx.post("https://api.x.com/2/media/upload", headers=headers, timeout=60,
                           data={"media_category": "tweet_image", "media_type": "image/png"},
                           files={"media": f})
        m.raise_for_status()
        body["media"] = {"media_ids": [str(m.json()["data"]["id"])]}
    r = httpx.post("https://api.x.com/2/tweets", headers=headers, json=body, timeout=30)
    r.raise_for_status()
    return r.json()["data"]["id"]
