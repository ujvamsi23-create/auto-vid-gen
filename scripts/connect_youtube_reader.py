"""One-time separate read-only Google consent for public video metadata."""
from __future__ import annotations

import logging
import os
import sys
import tempfile
from pathlib import Path

from google_auth_oauthlib.flow import InstalledAppFlow
from google.auth.transport.requests import AuthorizedSession

from src.config import get_settings

READ = "https://www.googleapis.com/auth/youtube.readonly"


def connect():
    settings = get_settings()
    if not settings.youtube_client_id or not settings.youtube_client_secret:
        raise RuntimeError("Missing application credentials")
    config = {"installed": {
        "client_id": settings.youtube_client_id, "client_secret": settings.youtube_client_secret,
        "auth_uri": "https://accounts.google.com/o/oauth2/auth",
        "token_uri": "https://oauth2.googleapis.com/token", "redirect_uris": ["http://localhost"]}}
    flow = InstalledAppFlow.from_client_config(config, scopes=[READ], autogenerate_code_verifier=True)
    print("Starting separate YouTube read-only consent in the default browser.", flush=True)
    creds = flow.run_local_server(
        host="localhost", port=0, open_browser=True, timeout_seconds=1800,
        authorization_prompt_message=None, prompt="consent", access_type="offline",
        success_message="Google sign-in returned. You can close this tab. Codex will verify the read-only connection.")
    if not creds.refresh_token or set(creds.granted_scopes or creds.scopes or []) != {READ}:
        raise RuntimeError("Missing read-only consent")
    # Confirm a public channel lookup before changing the reader's saved token.
    from src.youtube_reader import _items
    from src.comedy_sources import CHANNELS
    channel = next(iter(CHANNELS))
    with AuthorizedSession(creds) as session:
        items = _items(session, "channels", part="id", id=channel, fields="items(id)")
        if not any(item.get("id") == channel for item in items):
            raise RuntimeError("YouTube metadata verification failed")
    root = settings.data_dir / "creator_clips"
    root.mkdir(parents=True, exist_ok=True)
    target = root / ".youtube-reader-token"
    with tempfile.NamedTemporaryFile(dir=root, mode="w", delete=False, encoding="utf-8") as f:
        f.write(creds.refresh_token)
    try:
        os.replace(f.name, target)
    finally:
        Path(f.name).unlink(missing_ok=True)
    print("Read-only credentials saved. Upload credentials were left intact.", flush=True)


if __name__ == "__main__":
    logging.disable(logging.CRITICAL)
    try:
        connect()
    except Exception as exc:
        print("Google read-only sign-in did not complete (" + type(exc).__name__ + ").", file=sys.stderr)
        sys.exit(1)
