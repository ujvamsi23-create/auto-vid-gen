"""Interactive OAuth2 helper to obtain a least-privilege YouTube upload refresh token."""

from __future__ import annotations

import os
import sys
from pathlib import Path
import sqlite3

from dotenv import load_dotenv, set_key
from google_auth_oauthlib.flow import InstalledAppFlow


SCOPES = ["https://www.googleapis.com/auth/youtube.upload"]
ROOT = Path(__file__).resolve().parents[1]
AUTH_HALT = "YouTube OAuth invalid_grant - renew upload consent"


def clear_auth_hold(db_path):
    if not db_path.is_file():
        return
    with sqlite3.connect(db_path, timeout=15) as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT value FROM pipeline_state WHERE key='halt_reason'").fetchone()
        if row and row[0] == AUTH_HALT:
            db.execute("UPDATE pipeline_state SET value='false', updated_at=CURRENT_TIMESTAMP WHERE key='halted_for_manual_review'")
            db.execute("UPDATE pipeline_state SET value='Upload consent renewed', updated_at=CURRENT_TIMESTAMP WHERE key='halt_reason'")


def main() -> int:
    load_dotenv(ROOT / ".env")
    client_id = os.getenv("YOUTUBE_CLIENT_ID", "").strip()
    client_secret = os.getenv("YOUTUBE_CLIENT_SECRET", "").strip()

    if not client_id or not client_secret:
        print("Set YOUTUBE_CLIENT_ID and YOUTUBE_CLIENT_SECRET in .env first.", file=sys.stderr)
        return 1

    client_config = {
        "installed": {
            "client_id": client_id,
            "client_secret": client_secret,
            "auth_uri": "https://accounts.google.com/o/oauth2/auth",
            "token_uri": "https://oauth2.googleapis.com/token",
            "redirect_uris": ["http://localhost"],
        }
    }

    flow = InstalledAppFlow.from_client_config(client_config, scopes=SCOPES)
    try:
        creds = flow.run_local_server(
            host="localhost",
            port=0,
            access_type="offline",
            prompt="select_account consent",
            timeout_seconds=600,
            authorization_prompt_message=(
                "Approve YouTube uploads for your channel in the browser window "
                "(or copy and open this URL in your signed-in Chrome profile):\n{url}\n"
            ),
        )
        if not creds.refresh_token or not creds.has_scopes(SCOPES):
            print("No upload permission received. Settings unchanged.")
            return 1
        from google.auth.transport.requests import Request
        creds.refresh(Request())
    except Exception as exc:
        print("Consent could not be verified. Settings unchanged.", type(exc).__name__, str(exc)[:200])
        return 1
    if not set_key(str(ROOT / ".env"), "YOUTUBE_REFRESH_TOKEN", creds.refresh_token)[0]:
        return 1
    clear_auth_hold(ROOT / "data" / "history.db")
    print("Upload consent renewed. Other review holds and upload limits remain in place.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
