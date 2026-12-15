"""Finds your Facebook Page / Instagram IDs and a Page token, and saves them into .env.

Usage:
  1. Put a user token from the Graph API Explorer in .env as META_USER_TOKEN
     (optionally META_APP_ID + META_APP_SECRET to exchange it for a long-lived one).
  2. python -m app.main meta-setup [page name]
The Page token derived from a long-lived user token does not expire.
"""
import sys

import httpx

from .config import ROOT, env

GRAPH = "https://graph.facebook.com/v21.0"


def _set_env(values: dict):
    path = ROOT / ".env"
    lines = path.read_text(encoding="utf-8").splitlines()
    for key, val in values.items():
        for i, line in enumerate(lines):
            if line.startswith(f"{key}="):
                lines[i] = f"{key}={val}"
                break
        else:
            lines.append(f"{key}={val}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _get(path: str, **params):
    r = httpx.get(f"{GRAPH}/{path}", params=params, timeout=30)
    if r.status_code >= 400:
        raise SystemExit(f"Meta API error: {r.status_code} {r.json().get('error', {}).get('message', '')[:120].split(' ')[0:6]}")
    return r.json()


def run(page_name: str | None = None):
    token = env("META_USER_TOKEN")
    if not token:
        raise SystemExit("Set META_USER_TOKEN in .env first (user token from the Graph API Explorer).")
    if env("META_APP_ID") and env("META_APP_SECRET"):
        token = _get("oauth/access_token", grant_type="fb_exchange_token", client_id=env("META_APP_ID"),
                     client_secret=env("META_APP_SECRET"), fb_exchange_token=token)["access_token"]
        print("Exchanged for a long-lived user token.")
    pages = _get("me/accounts", fields="id,name,access_token,instagram_business_account", access_token=token).get("data", [])
    if not pages:
        # Pages managed through a business portfolio are missing from /me/accounts but readable by id.
        page_id = env("META_PAGE_ID") or env("FB_PAGE_ID") or (page_name if page_name and page_name.isdigit() else "")
        if not page_id:
            raise SystemExit("No Pages listed. Set META_PAGE_ID in .env (your Page id) and run again.")
        pages = [_get(page_id, fields="id,name,access_token,instagram_business_account", access_token=token)]
        if "access_token" not in pages[0]:
            raise SystemExit("Meta did not return a Page token. Check you have full control of the Page.")
    for p in pages:
        ig = p.get("instagram_business_account", {}).get("id", "none linked")
        print(f"- {p['name']} (page id {p['id']}, instagram: {ig})")
    chosen = [p for p in pages if page_name and p["name"].lower() == page_name.lower()] or (pages if len(pages) == 1 else [])
    if not chosen:
        raise SystemExit("Several Pages found. Re-run with the exact Page name: python -m app.main meta-setup \"Page name\"")
    p = chosen[0]
    values = {"FB_PAGE_ID": p["id"], "FB_PAGE_TOKEN": p["access_token"]}
    if "instagram_business_account" in p:
        values["IG_USER_ID"] = p["instagram_business_account"]["id"]
    else:
        print("Warning: no Instagram account is linked to this Page; IG_USER_ID not set.")
    _set_env(values)
    print(f"Saved {', '.join(values)} to .env for Page '{p['name']}'.")


if __name__ == "__main__":
    run(sys.argv[1] if len(sys.argv) > 1 else None)
