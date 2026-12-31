"""Autonomous OAuth2 publishing to YouTube Shorts and Instagram Reels."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import sqlite3
from contextlib import closing
from urllib.parse import quote, urlsplit
from typing import Callable, TYPE_CHECKING
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import requests
from src.public_copy import clean_description, publication_issue, public_tags
if TYPE_CHECKING:
    from src.config import Settings


class UnconfirmedPublication(RuntimeError):
    """Check the platform before resending this file."""


YOUTUBE_UPLOAD_SCOPE = ["https://www.googleapis.com/auth/youtube.upload"]
YOUTUBE_TOKEN_URI = "https://oauth2.googleapis.com/token"
YOUTUBE_CONNECTION_ERRORS = (ConnectionError, TimeoutError, requests.ConnectionError, requests.Timeout)


@dataclass
class PublishReport:
    """Per-platform upload outcomes for audit logging."""

    youtube_url: str | None = None
    instagram_url: str | None = None
    errors: list[str] | None = None
    quota_or_policy_halt: bool = False
    upload_cooldown_hours: float = 0.0
    youtube_interrupted: bool = False


class Uploader:
    """Publishes rendered MP4s using least-privilege OAuth2 / Graph API tokens."""

    def __init__(self, settings: Settings, logger: logging.Logger) -> None:
        self.settings = settings
        self.logger = logger

    def upload_youtube_short(self, video_path: Path, package: dict[str, Any], mark_sending: Callable[[], None] = lambda: None) -> str:
        """Upload a documentary or a Short to YouTube."""
        issue = publication_issue(package)
        original = package.get("mode") == "original_comedy"
        if not issue and original:
            from src.original_comedy import release_issue
            issue = release_issue(package, video_path, self.settings.data_dir)
        if issue:
            raise ValueError(issue)
        if not (
            self.settings.youtube_client_id
            and self.settings.youtube_client_secret
            and self.settings.youtube_refresh_token
        ):
            raise ValueError("Missing YouTube OAuth2 credentials in environment variables.")

        from google.auth.transport.requests import Request
        from google.oauth2.credentials import Credentials
        from googleapiclient.discovery import build
        from googleapiclient.http import MediaIoBaseUpload

        creds = Credentials(
            token=None,
            refresh_token=self.settings.youtube_refresh_token,
            token_uri=YOUTUBE_TOKEN_URI,
            client_id=self.settings.youtube_client_id,
            client_secret=self.settings.youtube_client_secret,
            scopes=YOUTUBE_UPLOAD_SCOPE,
        )
        creds.refresh(Request())

        youtube = build("youtube", "v3", credentials=creds, cache_discovery=False)
        is_longform = package.get("format") == "16:9" or bool(package.get("chapters"))
        raw_title = re.sub(r"[<>]", "", str(package["title"]).strip())
        if is_longform:
            title = raw_title[:95]
        else:
            title = raw_title if "#shorts" in raw_title.lower() else f"{raw_title[:87]} #shorts"
        hashtags = " ".join(public_tags(package.get("hashtags", ["#documentary" if is_longform else "#shorts"])))
        cta = re.sub(r"[<>]", "", clean_description(getattr(self.settings, "monetization_cta", "")))
        cta_block = f"\n\n{cta}" if cta else ""
        chapters_block = ""
        if package.get("chapter_timestamps"):
            chapters_block = "\n\nChapters:\n" + "\n".join(str(ts) for ts in package["chapter_timestamps"])
        raw_desc = re.sub(r"[<>]", "", clean_description(package["description"]))
        disclosure = "" if original else "This video includes AI-assisted production and synthetic narration.\n\n"
        description = (
            f"{raw_desc}"
            f"{chapters_block}"
            f"{cta_block}\n\n"
            f"{disclosure}"
            f"{hashtags}"
        )
        tags = [t.lstrip("#") for t in hashtags.split()]
        genre = str(package.get("genre", "")).lower()
        category_id = "25" if (is_longform and genre in {"geopolitics", "current_affairs"}) else ("27" if is_longform else "24")
        if original:
            category_id = "23"

        body = {
            "snippet": {
                "title": title[:95],
                "description": description[:4900],
                "tags": tags[:15],
                "categoryId": category_id,
            },
            "status": {
                "privacyStatus": self.settings.youtube_privacy_status,
                "selfDeclaredMadeForKids": False,
                "containsSyntheticMedia": not original,
            },
        }

        self.logger.info("Uploading '%s' to YouTube as a %s...", title, "long-form video" if is_longform else "Short")
        with video_path.open("rb") as stream:
            media = MediaIoBaseUpload(stream, mimetype="video/mp4", chunksize=8 * 1024 * 1024, resumable=True)
            request = youtube.videos().insert(part="snippet,status", body=body, media_body=media)
            mark_sending()
            video_id = self._send_youtube_chunks(request)

        url = f"https://www.youtube.com/watch?v={video_id}" if is_longform else f"https://youtube.com/shorts/{video_id}"
        self.logger.info("YouTube %s published: %s", "video" if is_longform else "Short", url)
        return url

    def _send_youtube_chunks(self, request) -> str:
        response = None
        resume_attempts = 0
        while response is None:
            try:
                status, response = request.next_chunk(num_retries=3)
            except YOUTUBE_CONNECTION_ERRORS:
                # After a broken PUT the client probes the same session for
                # committed bytes (or the final ID). Never start a second insert.
                if not request.resumable_uri or resume_attempts >= 3:
                    raise
                resume_attempts += 1
                delay = 2 ** resume_attempts
                self.logger.warning("YouTube transfer interrupted. Resuming the same session in %ds", delay)
                time.sleep(delay)
                continue
            if status:
                self.logger.info("YouTube upload progress: %.1f%%", status.progress() * 100.0)

        return response["id"]

    def upload_instagram_reel(self, video_path: Path, package: dict[str, Any], mark_sending: Callable[[], None] = lambda: None) -> str:
        """Use Facebook Login with a professional account and linked Page."""
        user = self.settings.instagram_user_id
        token = self.settings.instagram_access_token
        hosted = self.settings.instagram_public_base_url
        version = os.getenv("META_GRAPH_VERSION", "v25.0")
        if not user.isdigit() or not token or not re.fullmatch(r"v[0-9]+[.][0-9]+", version):
            raise ValueError("Check Instagram credentials and Graph version")
        graph = f"https://graph.facebook.com/{version}"
        auth = {"Authorization": f"Bearer {token}"}
        issue = publication_issue(package)
        if issue:
            raise ValueError(issue)
        cta = clean_description(getattr(self.settings, "monetization_cta", ""))
        cta_block = f"\n\n{cta}" if cta else ""
        caption = f"{package['title']}\nAI-generated visuals and narration.\n\n{clean_description(package['description'])}{cta_block}\n\n"
        caption += " ".join(public_tags(package.get("hashtags", []))[:5])
        fields = {"media_type": "REELS", "caption": caption[:2200], "share_to_feed": "true"}
        if hosted:
            if urlsplit(hosted).scheme != "https" or not urlsplit(hosted).hostname:
                raise ValueError("Instagram media must use HTTPS")
            fields["video_url"] = f"{hosted.rstrip('/')}/{quote(video_path.name)}"
        else:
            fields["upload_type"] = "resumable"
        created = requests.post(f"{graph}/{user}/media", headers=auth, data=fields, timeout=60)
        created.raise_for_status()
        container = created.json()
        cid = container["id"]
        if not hosted:
            # Never forward the token to arbitrary hosts or redirects.
            uri = container["uri"]
            if urlsplit(uri).scheme != "https" or urlsplit(uri).netloc != "rupload.facebook.com":
                raise ValueError("Unexpected Meta upload host")
            with video_path.open("rb") as stream:
                uploaded = requests.post(uri, headers={
                    "Authorization": f"OAuth {token}", "offset": "0",
                    "file_size": str(video_path.stat().st_size),
                    "Content-Type": "application/octet-stream",
                }, data=stream, timeout=300, allow_redirects=False)
            uploaded.raise_for_status()
            if not uploaded.json().get("success"):
                raise RuntimeError("Instagram file transfer failed")

        for _ in range(6):
            status = requests.get(f"{graph}/{cid}", headers=auth,
                                  params={"fields": "status_code"}, timeout=30)
            status.raise_for_status()
            code = status.json()["status_code"]
            if code == "FINISHED":
                break
            if code in {"ERROR", "EXPIRED"}:
                raise RuntimeError("Instagram rejected media container")
            time.sleep(60)
        else:
            raise TimeoutError("Instagram processing timed out")

        mark_sending()
        published = requests.post(f"{graph}/{user}/media_publish", headers=auth,
                                  data={"creation_id": cid}, timeout=60)
        published.raise_for_status()
        media_id = published.json()["id"]
        fallback = f"ig://media/{media_id}"
        try:
            link = requests.get(f"{graph}/{media_id}", headers=auth,
                                params={"fields": "permalink"}, timeout=30)
            link.raise_for_status()
            return link.json().get("permalink") or fallback
        except (requests.RequestException, ValueError, AttributeError):
            return fallback

    def _once(self, db, platform, digest, upload, path, package):
        """Reserve the irreversible send atomically. NULL means pending or uncertain."""
        key = (platform, digest)
        lookup = "SELECT url FROM receipts WHERE platform=? AND sha256=?"
        prior = db.execute(lookup, key).fetchone()
        if prior:
            if prior[0]:
                return prior[0]
            raise UnconfirmedPublication()

        def reserve():
            with db:
                inserted = db.execute("INSERT OR IGNORE INTO receipts VALUES (?, ?, NULL)", key)
                if not inserted.rowcount:
                    raise UnconfirmedPublication()

        url = upload(path, package, reserve)
        with db:
            db.execute("UPDATE receipts SET url=? WHERE platform=? AND sha256=?", (url, *key))
        return url

    def publish_all(self, video_path: Path, package: dict[str, Any]) -> PublishReport:
        """Return prior successes on replay. Only retry failures before submission."""
        report = PublishReport(errors=[])
        is_longform = package.get("format") == "16:9" or bool(package.get("chapters"))
        targets = (("youtube", self.settings.enable_youtube_upload, self.upload_youtube_short),
                   ("instagram", self.settings.enable_instagram_upload and not is_longform
                    and package.get("mode") != "original_comedy", self.upload_instagram_reel))
        if not any(enabled for _, enabled, _ in targets):
            return report
        issue = publication_issue(package)
        if issue:
            report.errors.append(issue)
            return report
        with video_path.open("rb") as video:
            digest = hashlib.sha256()
            for chunk in iter(lambda: video.read(1024 * 1024), b""):
                digest.update(chunk)
            fingerprint = digest.hexdigest()
        self.settings.data_dir.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.settings.data_dir / "publications.sqlite3")) as db:
            db.execute("CREATE TABLE IF NOT EXISTS receipts "
                       "(platform TEXT, sha256 TEXT, url TEXT, PRIMARY KEY(platform, sha256))")
            for name, enabled, upload in targets:
                if not enabled:
                    continue
                try:
                    url = self._once(db, name, fingerprint, upload, video_path, package)
                    setattr(report, name + "_url", url)
                except Exception as exc:
                    # Raw HTTP errors may contain tokens and resumable upload URLs.
                    status = getattr(getattr(exc, "response", None), "status_code", None)
                    status = status or getattr(getattr(exc, "resp", None), "status", None)
                    detail = ""
                    raw_content = getattr(exc, "content", None)
                    if isinstance(raw_content, (bytes, bytearray)):
                        try:
                            err_json = json.loads(raw_content.decode("utf-8", errors="ignore")).get("error", {})
                            reason = (err_json.get("errors") or [{}])[0].get("reason", "")
                            err_msg = str(err_json.get("message", ""))[:160]
                            if reason or err_msg:
                                detail = f" [{reason}: {err_msg}]"
                        except Exception:
                            detail = ""
                    message = f"{name} failed ({type(exc).__name__}, HTTP {status or 'unknown'}){detail}"
                    low_msg = message.lower()
                    is_daily_upload_cap = name == "youtube" and status in (400, 403, 429) and (
                        "uploadlimitexceeded" in low_msg
                        or "dailylimitexceeded" in low_msg
                        or "exceeded the number of videos" in low_msg
                    )
                    # A confirmed upload-limit rejection did not publish a video.
                    if status == 400 or is_daily_upload_cap:
                        with db:
                            db.execute("DELETE FROM receipts WHERE platform=? AND sha256=? AND url IS NULL", (name, fingerprint))
                    pending = db.execute("SELECT 1 FROM receipts WHERE platform=? AND sha256=? "
                                         "AND url IS NULL", (name, fingerprint)).fetchone()
                    if pending:
                        message += f" Verify publication manually before retrying SHA256 {fingerprint}."
                    if name == "youtube" and not pending and type(exc).__name__ == "RefreshError" and any(
                        isinstance(arg, dict) and arg.get("error") == "invalid_grant" for arg in exc.args
                    ):
                        message = "YouTube OAuth invalid_grant - renew upload consent"
                        report.quota_or_policy_halt = True
                    elif is_daily_upload_cap:
                        report.upload_cooldown_hours = 6.0
                    elif status in {401, 403, 429} or any(
                        word in str(exc).lower() for word in ("quota", "policy", "copyright")
                    ):
                        report.quota_or_policy_halt = True
                    elif name == "youtube" and status is None and isinstance(exc, YOUTUBE_CONNECTION_ERRORS):
                        # The NULL receipt and manual-review marker hold only
                        # this MP4. A dropped connection is not a channel ban.
                        report.youtube_interrupted = True
                    elif pending:
                        report.quota_or_policy_halt = True
                    self.logger.error(message)
                    report.errors.append(message)
        return report
