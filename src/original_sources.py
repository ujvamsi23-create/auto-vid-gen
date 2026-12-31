"""Free creator recordings. Keep discovery, audience evidence and permission separate."""
from __future__ import annotations

import html
import json
import re
import time
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from urllib.parse import quote, unquote, urlsplit

from src.comedy_sources import CHANNELS, MIN_VIEWS, SEARCH, WINDOW, _read, _recent, save
from src.public_copy import has_production_text

CREATORS = {**CHANNELS, "UCNyeSfUfffmJXwA2_tmNG9A": "The Screen Patti",
            "UC7sRFTKIbH4NNpFXmpUAWuA": "Be YouNick"}
CC0 = "https://creativecommons.org/publicdomain/zero/1.0/"
ARCHIVE = "https://archive.org"
COMMONS = "https://commons.wikimedia.org"
# Do not make requests to arbitrary federated servers, model outputs or description URLs.
PEERS = {"aperi.tube", "framatube.org", "peertube.tv", "tube.tchncs.de", "video.ploud.fr",
         "tilvids.com", "peertube.social", "video.blender.org", "peertube.uno"}
UUID = r"[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}"
ITEM = r"[A-Za-z0-9][A-Za-z0-9_.-]{1,170}"
EXCLUDE = re.compile(r"\b(?:re[- ]?upload(?:ed)?|reposts?|compilation|fan edit|copyrighted|"
                     r"all rights reserved|non[- ]?commercial|permission required|not (?:cc0|for reuse)|"
                     r"no (?:reposting|redistribution|reuse)|except|excluding|third[- ]party|"
                     r"not (?:my|our) (?:work|video)|music by|soundtrack|song|remix|stock footage|"
                     r"ai[- ]generated|synthetic|nsfw|adult only|kids?|children|sponsored)\b|#ad\b", re.I)
MAX_SIZE = 420 * 1024**2


def release(text):
    """Require affirmative first-person rights, original sound and no music before fetching media."""
    text = " ".join(html.unescape(text or "").lower().split())
    if EXCLUDE.search(text) or re.search(r"\b(?:not|don't|never|cannot|can't|do not|unless|only if)\b", text):
        return False
    grant = re.search(r"\b(?:i|we) (?:hereby )?(?:release|dedicate|publish) (?:this|my|our) "
                      r"(?:original )?(?:video|film|recording|clip|work) (?:and |including |with )"
                      r"(?:(?:all|the|its) )?(?:original )?(?:sound|audio|sound recording) "
                      r"(?:under|as|using|via) (?:the )?cc0\b", text)
    original = re.search(r"\b(?:(?:i|we) (?:filmed|recorded|created|own|made|shot) "
                         r"(?:this|all|both|the)|(?:my|our) (?:own|original) (?:video|recording|work|footage))\b", text)
    silent_music = re.search(r"\b(?:no music|without music|music[- ]free|no background music or songs)\b", text)
    # Also accept an explicit rights statement with a separate CC0 notice.
    owner = re.search(r"\b(?:i|we) own (?:all (?:the )?rights to )?(?:both )?(?:this |the )?"
                      r"(?:video|footage) and (?:its |the |all )?(?:original )?(?:audio|sound)\b", text)
    cc0 = re.search(r"\bcc0(?: 1\.0)?\b|creativecommons\.org/publicdomain/zero/1\.0", text)
    explicit = re.search(r"\b(?:this (?:video|clip|recording|work)|both (?:video|picture) and audio) "
                         r"(?:is |are )?(?:released|licensed|dedicated) (?:under|as) cc0\b", text)
    return bool(((grant and original) or (owner and cc0 and (explicit or
                 re.search(r"(?:^|[.!?\n])\s*(?:license:?\s*)?cc0(?: 1\.0)?(?:[.!?]|$)", text)))) and silent_music)


def _clean(title):
    title = " ".join(re.sub(r"(?:^|\s)#[\w]+", "", title or "").split())
    if not 4 <= len(title) <= 120 or has_production_text(title) or EXCLUDE.search(title):
        raise ValueError("Ineligible title")
    return title


def _feed(channel, now):
    xml = _read("https://www.youtube.com/feeds/videos.xml", params={"channel_id": channel})
    if b"<!DOCTYPE" in xml.upper():
        raise ValueError("Invalid feed")
    rows = []
    for entry in ET.fromstring(xml).findall("{*}entry"):
        stats = entry.find(".//{*}statistics")
        if stats is None or entry.findtext("{*}channelId") != channel:
            continue
        key = entry.findtext("{*}videoId") or ""
        stamp = entry.findtext("{*}published") or ""
        views = int(stats.get("views") or 0)
        if not re.fullmatch(r"[A-Za-z0-9_-]{11}", key) or views < MIN_VIEWS or not _recent(stamp, now):
            continue
        rows.append(dict(channel=channel, creator=CREATORS[channel], video_id=key, views=views,
                         title=entry.findtext("{*}title"), published=stamp,
                         declaration=entry.findtext(".//{*}description") or ""))
    return rows


def _linked(row):
    """A direct public master identified by the creator, never the YouTube stream."""
    if not release(row["declaration"]):
        return None
    matches = []
    for url in re.findall(r"https://[^\s<>]+", row["declaration"]):
        if re.fullmatch(re.escape(ARCHIVE) + r"/details/" + ITEM, url, re.ASCII):
            matches.append(("archive", url.rsplit("/", 1)[-1]))
        elif url.startswith(COMMONS + "/wiki/File:"):
            name = unquote(url.split("/wiki/File:")[1])
            if re.fullmatch(r"[\w .(),-]{2,190}\.(?:webm|mp4)", name, re.I):
                matches.append(("commons", name))
        else:
            peer = re.fullmatch(r"https://([a-z0-9.-]+)/videos/watch/(" + UUID + ")", url)
            if peer and peer[1] in PEERS:
                matches.append(("peertube", peer[1] + "/" + peer[2]))
    if len(set(matches)) != 1:
        return None
    return {**row, "provider": matches[0][0], "master": matches[0][1], "title": _clean(row["title"])}


def _cc0(url):
    return str(url).replace("http://", "https://").rstrip("/") == CC0.rstrip("/")


def _archive(key, row):
    if not re.fullmatch(ITEM, key):
        raise ValueError("Invalid item")
    data = json.loads(_read(ARCHIVE + "/metadata/" + key))
    m = data["metadata"]
    if (m["identifier"] != key or m["mediatype"] != "movies" or not _cc0(m.get("licenseurl"))
            or str(m["creator"]).casefold() != row["creator"].casefold() or data.get("is_dark")
            or m.get("access-restricted-item") or EXCLUDE.search(str(m.get("description", "")))):
        raise ValueError("Unconfirmed archive master")
    files = [f for f in data["files"] if f.get("source") == "original"
             and re.fullmatch(r"[\w .()-]{1,200}\.(?:mp4|webm|mov)", f["name"], re.I)]
    if len(files) != 1:
        raise ValueError("Ambiguous archive recording")
    f = files[0]
    return ARCHIVE + "/download/" + key + "/" + quote(f["name"]), int(f["size"])


def _commons(name, row):
    if not re.fullmatch(r"[\w .(),-]{2,190}\.(?:webm|mp4)", name, re.I):
        raise ValueError("Invalid file")
    data = json.loads(_read(COMMONS + "/w/api.php", params={
        "action": "query", "titles": "File:" + name, "prop": "imageinfo",
        "iiprop": "url|user|size|extmetadata|mediatype", "format": "json"}))
    page, = data["query"]["pages"].values()
    file, = page["imageinfo"]
    ext = file["extmetadata"]
    if (file["mediatype"] != "VIDEO" or ext["LicenseShortName"]["value"] != "CC0"
            or "own work" not in ext["Credit"]["value"].lower()
            or file["user"].replace("_", " ").casefold() != row["creator"].casefold()
            or not file["url"].startswith("https://upload.wikimedia.org/wikipedia/commons/")):
        raise ValueError("Unconfirmed Commons master")
    return file["url"], int(file["size"])


def _peer_record(key):
    host, ident = key.split("/")
    if host not in PEERS or not re.fullmatch(UUID, ident):
        raise ValueError("Unknown PeerTube origin")
    origin = "https://" + host
    v = json.loads(_read(origin + "/api/v1/videos/" + ident))
    if (v["uuid"] != ident or v["account"]["host"] != host or v.get("isLocal") is not True
            or v.get("nsfw") is not False or v.get("isLive") or v.get("downloadEnabled") is not True
            or v["category"]["id"] != 9 or v["licence"]["id"] != 7 or v["privacy"]["id"] != 1
            or v.get("commercialContent") or v.get("blacklisted")):
        raise ValueError("Unconfirmed PeerTube release")
    return v


def _peer(key, row):
    v = _peer_record(key)
    if (v["account"]["displayName"].casefold() != row["creator"].casefold()
            or not release(v.get("description")) or EXCLUDE.search(v["name"])):
        raise ValueError("Missing owner declaration")
    if not row.get("channel") and (
            v["views"] < MIN_VIEWS or v["publishedAt"] != row["published"]
            or v["description"] != row["declaration"] or _clean(v["name"]) != row["title"]):
        raise ValueError("The original post changed")
    files = v.get("files", []) + [f for playlist in v.get("streamingPlaylists", [])
                                  for f in playlist.get("files", [])]
    host, ident = key.split("/")
    for f in files:
        url = f.get("fileDownloadUrl") or ""
        if (f.get("hasAudio") is True and f["resolution"]["id"] >= 1080
                and url.startswith("https://" + host + "/download/") and ident in url
                and re.fullmatch(r"[\w./-]+\.mp4", urlsplit(url).path)):
            return url, int(f["size"])
    raise ValueError("No downloadable Full HD original sound")


def resolve(row):
    if row.get("channel"):
        if (row.get("channel") not in CREATORS or _linked(row) != row
                or CREATORS[row["channel"]] != row["creator"]):
            raise ValueError("No matching creator release")
    elif row["provider"] != "peertube" or not release(row["declaration"]):
        raise ValueError("Unverified source")
    url, size = {"peertube": _peer, "archive": _archive, "commons": _commons}[row["provider"]](row["master"], row)
    if not 4096 <= size <= MAX_SIZE:
        raise ValueError("Invalid master size")
    return url, size


def _peer_search(now):
    since = (now - timedelta(days=WINDOW)).strftime("%Y-%m-%dT%H:%M:%SZ")
    data = json.loads(_read(SEARCH, params={"categoryOneOf": 9, "licenceOneOf": 7, "nsfw": "false",
                                           "count": 100, "startDate": since, "sort": "-views"}))
    rows = [x for x in data["data"] if x.get("nsfw") is False and x["licence"]["id"] == 7
            and x["category"]["id"] == 9 and _recent(x["publishedAt"], now)]
    leads = []
    for x in rows:
        if x["views"] < MIN_VIEWS or x["account"]["host"] not in PEERS:
            continue
        key = x["account"]["host"] + "/" + x["uuid"]
        try:
            v = _peer_record(key)
            if (not release(v.get("description")) or v["views"] < MIN_VIEWS
                    or not _recent(v["publishedAt"], now)):
                continue
            leads.append(dict(provider="peertube", master=key, creator=_clean(v["account"]["displayName"]),
                              video_id=v["uuid"], published=v["publishedAt"], title=_clean(v["name"]),
                              declaration=v["description"], views=v["views"]))
        except (KeyError, ValueError, TypeError):
            continue
    return {"count": len(rows), "highest_views": max([x["views"] for x in rows] or [0])}, leads


def _archive_search(now):
    dates = f"[{(now-timedelta(days=WINDOW)):%Y-%m-%d} TO {now:%Y-%m-%d}]"
    data = json.loads(_read(ARCHIVE + "/advancedsearch.php", params={
        "q": "mediatype:movies AND (subject:comedy OR subject:funny OR subject:humor OR "
             "subject:prank OR subject:standup) AND licenseurl:*publicdomain*zero* AND date:" + dates,
        "fl[]": ["identifier", "downloads"], "sort[]": "downloads desc", "rows": 50, "output": "json"}))
    r = data["response"]
    # Archive downloads are not video views. An authoritative creator link supplies the latter.
    return {"count": r["numFound"], "highest_downloads": max([v.get("downloads", 0) for v in r["docs"]] or [0])}


def discover(root, logger, *, refresh=False):
    root.mkdir(parents=True, exist_ok=True)
    cache = root / "original-scan.json"
    if not refresh and cache.is_file() and 0 <= time.time() - cache.stat().st_mtime < 6*3600:
        try:
            previous = json.loads(cache.read_text(encoding="utf-8"))
            if isinstance(previous.get("eligible"), list) and (
                    not previous["unavailable"] or time.time() - cache.stat().st_mtime < 1200):
                return previous
        except (ValueError, KeyError, AttributeError):
            pass
    now = datetime.now(timezone.utc)
    report = {"checked": now.isoformat(), "creator_counts": {}, "eligible": [], "unavailable": []}
    with ThreadPoolExecutor(max_workers=3) as pool:
        futures = {ch: pool.submit(_feed, ch, now) for ch in CREATORS}
        futures["peertube"] = pool.submit(_peer_search, now)
        futures["archive"] = pool.submit(_archive_search, now)
        for name, future in futures.items():
            try:
                result = future.result()
                if name == "archive":
                    report[name] = result
                elif name == "peertube":
                    report[name], candidates = result
                    report["eligible"].extend(candidates)
                else:
                    report["creator_counts"][CREATORS[name]] = len(result)
                    for row in result:
                        try:
                            candidate = _linked(row)
                        except ValueError:
                            continue
                        if candidate:
                            report["eligible"].append(candidate)
            except Exception as exc:
                status = re.search(r"response (\d{3})", str(exc))
                reason = "HTTP " + status[1] if status else type(exc).__name__
                logger.warning("Source check unavailable for %s (%s)", CREATORS.get(name, name), reason)
                report["unavailable"].append(name)
    report["eligible"].sort(key=lambda v: v["views"], reverse=True)
    save(cache, report)
    return report
