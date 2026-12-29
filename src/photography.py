"""Collect relevant full-resolution photography for narration-led edits."""
from io import BytesIO
from pathlib import Path
import re
import time
from urllib.parse import urlparse

import requests
from PIL import Image, ImageOps

from src.render_guardrails import full_hd, score_clip_alignment

HEADERS = {"User-Agent": "ParallaxPulseMediaBot/1.0 (+https://github.com/ujvamsi23-create/auto-vid-gen)"}


def has_picture(image: Image.Image, *, vertical=False) -> bool:
    """Reject blank or nearly flat plates in the area visible to the camera."""
    preview = image.convert("L").resize((240, 240), Image.Resampling.BOX)
    if vertical:
        span = min(120, round(120 * (9/16) * image.height/image.width))
        preview = preview.crop((120-span, 0, 120+span, 240))
    low, high = preview.getextrema()
    if high - low < 28:
        return False
    # A tiny logo or timestamp on a black leader does not make it a usable image.
    histogram = preview.histogram()
    return sum(histogram[low+16:]) > preview.width * preview.height * .01


def save_hd_photo(url: str, path: Path, *, vertical: bool = False) -> bool:
    """Require native resolution, even if the provider returned a smaller derivative."""
    if urlparse(url).hostname not in {"images-assets.nasa.gov", "upload.wikimedia.org", "thumb.wikimedia.org"}:
        return False
    try:
        with requests.get(url, headers=HEADERS, timeout=10, stream=True) as resp:
            resp.raise_for_status()
            buf = BytesIO()
            for chunk in resp.iter_content(131072):
                buf.write(chunk)
                if buf.tell() > 24_000_000:
                    return False
        with Image.open(buf) as im:
            if not full_hd(*im.size) or im.width * im.height > 55_000_000:
                return False
            image = ImageOps.exif_transpose(im)
            if vertical and (image.height < 1920 or image.width > 1.9 * image.height):
                return False
            if not has_picture(image, vertical=vertical):
                return False
            image.convert("RGB").save(path, quality=96, subsampling=0)
        return True
    except (OSError, ValueError, Image.DecompressionBombError, requests.RequestException):
        return False


def relevant_photo(subject, title):
    # A shared word can describe an entirely different place, e.g. Idaho's lava beds.
    if re.search(r"\b(?:lunar|moon)\b", subject, re.I):
        if re.search(r"\b(?:idaho|national monument|new zealand|NZ|craters of the moon)\b", title, re.I):
            return False
        if "crater" in subject.lower() and "crater" not in title.lower():
            return False
    return score_clip_alignment(subject, title) >= .5


def commons_photos(queries, out_dir, max_images, *, vertical=False):
    """Find public domain photos and keep source links with the originals."""
    out_dir.mkdir(parents=True, exist_ok=True)
    seen = set()
    photos = []
    start = time.monotonic()
    for query in dict.fromkeys(queries):
        q = " ".join(re.findall(r"[\w-]+", str(query)))[:80]
        if not q or len(photos) >= max_images or time.monotonic()-start > 40:
            continue
        try:
            resp = requests.get("https://commons.wikimedia.org/w/api.php", params={
                "action": "query", "generator": "search", "gsrnamespace": 6,
                "gsrsearch": q + " filetype:bitmap", "gsrlimit": 24,
                "prop": "imageinfo", "iiprop": "url|size|extmetadata",
                "iiurlwidth": 3200, "format": "json",
            }, headers=HEADERS, timeout=9)
            resp.raise_for_status()
            pages = resp.json().get("query", {}).get("pages", {}).values()
        except (requests.RequestException, ValueError):
            continue
        for page in sorted(pages, key=lambda p: p.get("index", 999)):
            if len(photos) >= max_images or time.monotonic()-start > 40:
                break
            name = page.get("title", "")
            info = (page.get("imageinfo") or [{}])[0]
            license_name = info.get("extmetadata", {}).get("LicenseShortName", {}).get("value")
            if license_name not in ("Public domain", "CC0") or name in seen:
                continue
            if not full_hd(info.get("width", 0), info.get("height", 0)):
                continue
            if not relevant_photo(q, name) or not name.lower().endswith((".jpg", ".jpeg", ".png")):
                continue
            seen.add(name)
            path = out_dir / f"commons_{len(photos):02d}.jpg"
            url = info.get("thumburl") or info.get("url", "")
            if save_hd_photo(url, path, vertical=vertical):
                credit = f"Wikimedia Commons ({license_name}) https://commons.wikimedia.org/?curid={page['pageid']}"
                photos.append((path, name, credit))
    return photos


def nasa_photos(q, root, limit, *, vertical=False):
    """Request image originals directly, never the search preview."""
    if not q or limit < 1:
        return []
    try:
        nasa = requests.get("https://images-api.nasa.gov/search",
                            params={"q": q, "media_type": "image"}, headers=HEADERS, timeout=8)
        nasa.raise_for_status()
        items = nasa.json().get("collection", {}).get("items", [])
    except (requests.RequestException, ValueError):
        return []
    seen = set()
    photos = []
    start = time.monotonic()
    for item in items[:22]:
        if len(photos) >= limit or time.monotonic() - start > 50:
            break
        meta = (item.get("data") or [{}])[0]
        title = str(meta.get("title") or "")
        asset = str(meta.get("nasa_id") or "")
        if asset in seen or not re.fullmatch(r"[a-zA-Z0-9_.-]+", asset) or asset in {".", ".."}:
            continue
        if not relevant_photo(q, title) or re.search(
            r"copyright|©|all rights reserved|licensed by", str(meta.get("description", "")), re.I
        ):
            continue
        seen.add(asset)
        url = f"https://images-assets.nasa.gov/image/{asset}/{asset}~orig.jpg"
        path = root / f"nasa_{len(photos)}.jpg"
        if save_hd_photo(url, path, vertical=vertical):
            by = str(meta.get("photographer") or "")[:65]
            creator = by if by.upper().startswith("NASA") else ("NASA " + by).strip()
            credit = f"{creator} https://images.nasa.gov/details/{asset}"
            photos.append((path, title, credit))
    return photos
