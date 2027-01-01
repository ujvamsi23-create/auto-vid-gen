"""Read public video metadata only. This client cannot publish or fetch media."""
from __future__ import annotations

import os
import re
from datetime import timedelta
from itertools import islice

import requests

from src.comedy_sources import MIN_VIEWS, WINDOW, _recent

BASE = "https://www.googleapis.com/youtube/v3/"
READ = "https://www.googleapis.com/auth/youtube.readonly"


def _batches(keys):
    it = iter(keys)
    while batch := list(islice(it, 50)):
        yield batch


def connect(root):
    """Keep read consent and API keys strictly separate from the upload token."""
    token = root / ".youtube-reader-token"
    key = os.environ.get("YOUTUBE_DATA_API_KEY") or os.environ.get("YOUTUBE_API_KEY")
    if not token.is_file() and not key:
        return None
    session = requests.Session()
    if key:
        session.headers["X-Goog-Api-Key"] = key
    else:
        from google.auth.transport.requests import Request
        from google.oauth2.credentials import Credentials
        from src.config import get_settings
        settings = get_settings()
        creds = Credentials(token=None, refresh_token=token.read_text(encoding="utf-8").strip(),
                            client_id=settings.youtube_client_id, client_secret=settings.youtube_client_secret,
                            token_uri="https://oauth2.googleapis.com/token", scopes=[READ])
        creds.refresh(Request())
        session.headers["Authorization"] = "Bearer " + creds.token
    return session


def _items(session, endpoint, **params):
    r = session.get(BASE + endpoint, params=params, timeout=(4, 12), allow_redirects=False)
    if r.status_code != 200:
        raise ValueError(f"YouTube response {r.status_code}")
    items = r.json()["items"]
    if not isinstance(items, list):
        raise ValueError("Invalid data response")
    return items


def video_details(session, ids, now):
    for batch in _batches(dict.fromkeys(ids)):
        data = _items(session, "videos", part="snippet,statistics,status", id=",".join(batch),
                      fields="items(id,snippet(channelId,channelTitle,title,publishedAt,description),"
                             "statistics(viewCount),status(privacyStatus,license))")
        for v in data:
            s = v["snippet"]
            views = int(v.get("statistics", {}).get("viewCount", 0))
            if (v["id"] not in batch or v["status"]["privacyStatus"] != "public"
                    or views < MIN_VIEWS or not _recent(s["publishedAt"], now)):
                continue
            yield dict(video_id=v["id"], channel=s["channelId"], creator=s["channelTitle"],
                       published=s["publishedAt"], title=s["title"], declaration=s.get("description", ""),
                       views=views, public_license=v["status"].get("license", ""))


def channel_posts(session, creators, now, logger):
    """Batch public channel and video lookups. Keep the attribution to the actual upload."""
    ids, ready, results = {}, set(), {}
    for batch in _batches(creators):
        channels = _items(session, "channels", part="contentDetails", id=",".join(batch), maxResults=50,
                          fields="items(id,contentDetails/relatedPlaylists/uploads)")
        for channel in channels:
            key = channel["id"]
            if key not in creators:
                continue
            try:
                playlist = channel["contentDetails"]["relatedPlaylists"]["uploads"]
                rows = _items(session, "playlistItems", playlistId=playlist, part="contentDetails",
                              maxResults=50, fields="items(contentDetails(videoId,videoPublishedAt))")
                for item in rows:
                    details = item["contentDetails"]
                    if details.get("videoPublishedAt") and not _recent(details["videoPublishedAt"], now):
                        continue
                    if re.fullmatch(r"[A-Za-z0-9_-]{11}", details["videoId"]):
                        ids[details["videoId"]] = key
                ready.add(key)
            except (ValueError, KeyError, requests.RequestException) as exc:
                logger.warning("Upload playlist unavailable for %s (%s)", creators[key], type(exc).__name__)
    for key in ready:
        results[key] = []
    for row in video_details(session, ids, now):
        key = row["channel"]
        if key in results and ids.get(row["video_id"]) == key:
            row["creator"] = creators[key]
            results[key].append(row)
    return results


def open_comedy(session, now):
    """Find other comedy creators. A Creative Commons flag alone never clears a recording."""
    since = (now - timedelta(days=WINDOW)).strftime("%Y-%m-%dT%H:%M:%SZ")
    ids = []
    for params in ({"videoLicense": "creativeCommon", "videoCategoryId": "23"},
                   {"q": 'comedy "CC0"|"public domain" funny -music -compilation'}):
        hits = _items(session, "search", part="id", type="video", maxResults=50,
                      videoDefinition="high", order="viewCount", publishedAfter=since,
                      safeSearch="strict", fields="items(id/videoId)", **params)
        ids.extend(v["id"]["videoId"] for v in hits)
    return list(video_details(session, ids, now))
