"""Public discovery feeds. Trend measurements never confer permission to copy a video."""
from __future__ import annotations

import hashlib
import json
import math
import re
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import requests

from src.media_utils import USER_AGENT
from src.render_guardrails import full_hd

CHANNELS = {
    "UCqwUrj10mAEsqezcItqvwEw": "BB Ki Vines",
    "UC7eHZXheF8nVOfwB2PEslMw": "Ashish Chanchlani",
    "UCVmEbEQUGXHVm-O9pqa3JWg": "Harsh Beniwal",
    "UC_vcKmg67vjMP7ciLnSxSHQ": "Amit Bhadana",
    "UCj22tfcQrWG7EMEKS0qLeEg": "CarryMinati",
    "UCNJcSUSzUeFm8W9P7UUlSeQ": "The Viral Fever",
    "UCtgGOdTlM-NdJ9rPKIYN8UQ": "Slayy Point",
    "UCt4atlExw8aj3Bm79nv1fig": "Round2hell",
}
# Only pass our own topic vocabulary on to the writer. Never use a feed as a script.
TOPICS = {
    "interview": r"interview|podcast|job|naukri|office|cubicles|pink slip|manager",
    "birthday": r"birthday|gift|party|surprise",
    "shopping": r"shop(?:ping)?|sale|sales|discount|delivery|online order|market|buy",
    "family": r"family|mummy|papa|parents|sibling|bhai|behn\w*|diwali|ghar|shaadi|house",
    "friends": r"friend\w*|dost\w*|college|school|exam\w*|movies?|reels?|gaming",
}
BASE = "https://mixkit.co"
LICENSE = BASE + "/license/#videoFree"
SEARCH = "https://sepiasearch.org/api/v1/search/videos"
SLUG = re.compile(r"/free-stock-video/([a-z0-9-]+)-([1-9]\d{1,8})/")
MAX_BYTES = 160 * 1024 * 1024
MIN_VIEWS = 100_000
WINDOW = 90


def save(path, value):
    scratch = path.with_suffix(".tmp")
    scratch.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    scratch.replace(path)


def _get(url, *, params=None, headers=None):
    response = requests.get(url, params=params, headers={"User-Agent": USER_AGENT, **(headers or {})},
                            timeout=(5, 15), allow_redirects=False, stream=True)
    if response.status_code not in {200, 206}:
        response.close()
        raise ValueError(f"Unexpected source response {response.status_code}")
    return response


def _read(url, *, params=None, headers=None, limit=3_000_000):
    with _get(url, params=params, headers=headers) as response:
        data = bytearray()
        for chunk in response.iter_content(65536):
            data.extend(chunk)
            if len(data) > limit:
                raise ValueError("Oversized discovery response")
    return bytes(data)


def _recent(stamp, now):
    delta = now - datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    return 0 <= delta.total_seconds() < WINDOW * 86400


def _credits(description):
    """Follow only exact links to a known licensing page, never uploader-provided download URLs."""
    paths = re.findall(r"https://mixkit\.co(/free-stock-video/[a-z0-9-]+-\d+/)(?=$|[\s?#),])",
                       description or "")
    return list(dict.fromkeys(path for path in paths if SLUG.fullmatch(path)))[:3]


def trends(xml, channel, now):
    if b"<!DOCTYPE" in xml.upper():
        raise ValueError("Invalid feed")
    root = ET.fromstring(xml)
    entries = []
    for entry in root.findall("{*}entry"):
        stats = entry.find(".//{*}statistics")
        if stats is None or entry.findtext("{*}channelId") != channel:
            continue
        title = entry.findtext("{*}title") or ""
        video = entry.findtext("{*}videoId") or ""
        stamp = entry.findtext("{*}published") or ""
        views = int(stats.get("views") or 0)
        if (not re.fullmatch(r"[\w-]{11}", video) or views < MIN_VIEWS or not _recent(stamp, now)
                or re.search(r"#ad\b|sponsored|paid promotion", title, re.I)):
            continue
        theme = next((k for k, pattern in TOPICS.items() if re.search(r"\b(?:" + pattern + r")\b", title, re.I)), None)
        age = (now - datetime.fromisoformat(stamp.replace("Z", "+00:00"))).days
        entries.append(dict(channel=CHANNELS[channel], video_id=video, published=stamp,
                            credits=_credits(entry.findtext(".//{*}description")),
                            views=views, theme=theme, score=round(math.log10(views) / (age + 7), 5)))
    return entries


def discover(root, logger):
    """Refresh at most twice daily. PeerTube tags alone are unverified leads."""
    path = root / "signals.json"
    now = datetime.now(timezone.utc)
    if path.exists() and 0 <= now.timestamp() - path.stat().st_mtime < 43200:
        try:
            cached = json.loads(path.read_text(encoding="utf-8"))
            if cached.get("feeds") == list(CHANNELS) and isinstance(cached.get("trends"), list):
                return cached
        except (ValueError, AttributeError):
            pass

    def check(channel):
        try:
            data = _read("https://www.youtube.com/feeds/videos.xml", params={"channel_id": channel})
            return trends(data, channel, now)
        except (requests.RequestException, ValueError, TypeError, ET.ParseError):
            logger.warning("No trend data from %s", CHANNELS[channel])
            return []

    with ThreadPoolExecutor(max_workers=3) as pool:
        hits = [e for rows in pool.map(check, CHANNELS) for e in rows]
    hits.sort(key=lambda hit: hit["score"], reverse=True)
    report = {"checked": now.isoformat(), "feeds": list(CHANNELS), "trends": hits, "cc0": None}
    try:
        data = json.loads(_read(SEARCH, params={
            "categoryOneOf": 9, "licenceOneOf": 7, "nsfw": "false", "count": 100,
            "startDate": (now - timedelta(days=WINDOW)).strftime("%Y-%m-%dT%H:%M:%SZ"), "sort": "-views"}))
        rows = [v for v in data["data"] if v.get("nsfw") is False and v["licence"]["id"] == 7
                and v["category"]["id"] == 9 and _recent(v["publishedAt"], now)]
        report["cc0"] = {"found": data.get("total"), "eligible_metadata": len(rows),
                         "highest_views": max((r["views"] for r in rows), default=0),
                         "leads": [{"url": r["url"], "views": r["views"], "date": r["publishedAt"],
                                    "credits": _credits(r.get("description"))}
                                   for r in rows if r["views"] >= MIN_VIEWS]}
    except (requests.RequestException, ValueError, KeyError, TypeError):
        logger.warning("No response from the CC0 comedy index")
    save(path, report)
    return report


def listing(tag):
    from bs4 import BeautifulSoup
    if not re.fullmatch("[a-z-]+", tag):
        raise ValueError("Invalid category")
    page = BeautifulSoup(_read(BASE + "/free-stock-video/" + tag + "/"), "html.parser")
    links = [node["href"] for node in page.select(".item-grid-card a[href]") if SLUG.fullmatch(node["href"])]
    return list(dict.fromkeys(links))


def free_video(row, url):
    return (row.get("@type") == "VideoObject" and row.get("@id") == url + "#video"
            and row.get("copyrightNotice") == "Free" and row.get("isAccessibleForFree") is True
            and row.get("license") == LICENSE and row.get("encodingFormat") == "video/mp4")


def metadata(path):
    from bs4 import BeautifulSoup
    match = SLUG.fullmatch(path)
    if not match:
        raise ValueError("Unknown provider page")
    url = BASE + path
    soup = BeautifulSoup(_read(url), "html.parser")
    if "Mixkit Stock Video Free License" not in soup.get_text(" ", strip=True):
        return None
    rows = [r for s in soup.select('script[type="application/ld+json"]')
            for r in json.loads(s.string).get("@graph", []) if r.get("@type") == "VideoObject"]
    if len(rows) != 1 or not free_video(rows[0], url):
        return None
    row = rows[0]
    duration = re.fullmatch(r"PT(\d+)M(\d+)S", row.get("duration", ""))
    if not duration or not 13 <= int(duration[1])*60 + int(duration[2]) <= 180:
        return None
    button = soup.select_one('input[data-label="Full HD"]')
    action = f"/free-stock-video/download/{match[2]}/?context=sidebar&type=1080p"
    if (not button or button.get("value") != action
            or not 0 < float(button.get("data-size", 0)) <= MAX_BYTES / 2**20):
        return None
    return {"page": url, "item": match[2], "action": action, "record": row}


def asset_url(info):
    from bs4 import BeautifulSoup
    doc = BeautifulSoup(_read(BASE + info["action"], headers={"Referer": info["page"]}), "html.parser")
    modal = doc.select_one("[data-download--modal-url-value]")
    url = modal["data-download--modal-url-value"] if modal else ""
    item = info["item"]
    if not re.fullmatch(rf"https://assets\.mixkit\.co/(?:[a-z0-9]{{28}}|videos/{item}/{item}-1080\.mp4)", url):
        raise ValueError("Invalid Full HD download link")
    return url


def _metadata_range(url, span):
    with _get(url, headers={"Range": "bytes=" + span}) as r:
        m = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", r.headers.get("Content-Range", ""))
        if r.status_code != 206 or not m or not 0 < int(m[3]) <= MAX_BYTES or int(m[2])-int(m[1]) >= 262144:
            raise ValueError("Cannot verify the media container")
        buf = r.raw.read(262144)
        if len(buf) != int(m[2])-int(m[1])+1:
            raise ValueError("Incomplete MP4 metadata")
        return buf, int(m[3])


def silent_size(url):
    """Check MP4 stream metadata before obtaining a silent stock master."""
    head, size = _metadata_range(url, "0-262143")
    if head[4:8] != b"ftyp":
        raise ValueError("Not an MP4")
    data = head
    if b"moov" not in data:
        data, total = _metadata_range(url, f"{max(size-262144, 0)}-{size-1}")
        if total != size:
            raise ValueError("Changing source")
    i = data.find(b"moov") - 4
    n = int.from_bytes(data[i:i+4], "big")
    movie = data[i:i+n]
    if i < 0 or n != len(movie) or b"vide" not in movie or b"soun" in movie:
        raise ValueError("Requires a verified silent master")
    return size


def download(info, root):
    """One selected asset for the current production only. Never fetch the listing's previews."""
    import cv2
    url = asset_url(info)
    size = silent_size(url)
    path = root / ("mixkit-" + info["item"] + ".mp4")
    temp = path.with_suffix(".part.mp4")
    digest = hashlib.sha256()
    try:
        with _get(url) as response, temp.open("wb") as handle:
            if response.status_code != 200 or response.headers.get("Content-Type", "").split(";")[0] != "video/mp4":
                raise ValueError("Unexpected media type")
            for chunk in response.iter_content(256*1024):
                if handle.tell() + len(chunk) > size:
                    raise ValueError("Oversized master")
                handle.write(chunk)
                digest.update(chunk)
        if temp.stat().st_size != size:
            raise ValueError("Incomplete download")
        stream = cv2.VideoCapture(str(temp))
        try:
            w, h = (int(stream.get(k)) for k in (cv2.CAP_PROP_FRAME_WIDTH, cv2.CAP_PROP_FRAME_HEIGHT))
            fps = stream.get(cv2.CAP_PROP_FPS)
            duration = stream.get(cv2.CAP_PROP_FRAME_COUNT) / fps if fps > 0 else 0
            if not full_hd(w, h) or not 12.5 <= duration <= 182 or not stream.read()[0]:
                raise ValueError("Insufficient source quality")
        finally:
            stream.release()
        receipt = {**info, "sha256": digest.hexdigest(), "file": path.name, "size": [w, h],
                   "duration": duration, "checked": datetime.now(timezone.utc).isoformat()}
        temp.replace(path)
        save(path.with_suffix(".json"), receipt)
        return receipt
    finally:
        temp.unlink(missing_ok=True)
