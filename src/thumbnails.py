"""Custom artwork for confirmed documentaries, independent of video submission."""
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import time
from io import BytesIO

from PIL import Image, ImageDraw, ImageFont
import requests

from src.catchup import acquire_pipeline_lock
from src.media_utils import create_gradient_backdrop
from src.process_utils import hidden_subprocess_kwargs
from src.uploader import YOUTUBE_TOKEN_URI, YOUTUBE_UPLOAD_SCOPE


def video_id(url):
    match = re.fullmatch(r"https://(?:www\.)?youtube\.com/(?:watch\?v=|shorts/)([-\w]{11})", url or "", re.ASCII)
    return match.group(1) if match else None


def check_image(content):
    with Image.open(BytesIO(content)) as img:
        if img.format != "JPEG" or img.size != (1280, 720) or len(content) > 2 * 1024**2:
            raise ValueError("Expected a 1280 x 720 JPEG smaller than 2 MiB")
        img.load()


def public_image(video):
    response = requests.get(f"https://i.ytimg.com/vi/{video}/maxresdefault.jpg",
                            params={"v": int(datetime.now().timestamp())}, timeout=12)
    response.raise_for_status()
    check_image(response.content)
    return response.content


def set_thumbnail(settings, video, content):
    from google.auth.transport.requests import AuthorizedSession
    from google.oauth2.credentials import Credentials
    credentials = Credentials(
        token=None, refresh_token=settings.youtube_refresh_token, token_uri=YOUTUBE_TOKEN_URI,
        client_id=settings.youtube_client_id, client_secret=settings.youtube_client_secret,
        scopes=YOUTUBE_UPLOAD_SCOPE,
    )
    with AuthorizedSession(credentials) as client:
        r = client.post("https://www.googleapis.com/upload/youtube/v3/thumbnails/set",
                        params={"videoId": video, "uploadType": "media"}, data=content,
                        headers={"Content-Type": "image/jpeg"}, timeout=(10, 35))
    if not r.ok:
        try:
            err = r.json()["error"]
            reason = err["errors"][0]["reason"]
            if reason == "forbidden":
                message = re.sub(r"https?://\S+|[\w-]{32,}", "[redacted]", err.get("message",""))
                reason += " " + message[:300]
        except (ValueError, KeyError, IndexError, TypeError):
            reason = "unknown"
        raise RuntimeError(f"YouTube thumbnail request failed (HTTP {r.status_code}, {reason})")
    data = r.json()
    if not data.get("items"):
        raise RuntimeError("Missing YouTube thumbnail receipt")
    return data


def atomic_write(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_bytes(content)
    tmp.replace(path)


def encode_image(source, target):
    ffmpeg = os.getenv("FFMPEG_BIN") or shutil.which("ffmpeg") or r"C:\Program Files (x86)\EaseUS\Fixo\ffmpeg.exe"
    with Image.open(source) as img:
        if img.format not in {"PNG", "JPEG"} or img.width < 1280 or abs(img.width / img.height - 16/9) > 0.04:
            raise ValueError("Choose a landscape 16:9 PNG or JPEG at least 1280 pixels wide")
        img.verify()
    result = subprocess.run([ffmpeg, "-loglevel", "error", "-nostdin", "-i", str(source.resolve()),
        "-vf", "scale=1280:720:flags=lanczos,setsar=1", "-frames:v", "1", "-q:v", "2",
        "-pix_fmt", "yuvj444p", "-f", "image2pipe", "-vcodec", "mjpeg", "-"],
        capture_output=True, check=True, timeout=45, **hidden_subprocess_kwargs())
    check_image(result.stdout)
    atomic_write(target, result.stdout)


class ThumbnailQueue:
    """Use existing episode reservations as the queue. Never submit or change a video."""
    def __init__(self, settings):
        self.settings = settings
        self.root = settings.data_dir / "thumbnails"

    def jobs(self):
        if not self.settings.enable_youtube_upload:
            return []
        with closing(sqlite3.connect(self.settings.db_path.as_uri() + "?mode=ro", uri=True)) as db:
            rows = db.execute("SELECT run_id,script_json,status,youtube_url FROM episodes "
                              "WHERE status IN ('PUBLISHED','IN_PROGRESS') ORDER BY id").fetchall()
        result = []
        for run, raw, status, url in rows:
            if not re.fullmatch(r"[a-fA-F0-9-]{36}", run):
                continue
            try:
                script = json.loads(raw)
            except (TypeError, ValueError):
                continue
            if not isinstance(script, dict) or script.get("format") != "16:9" or not script.get("chapters"):
                continue
            video = video_id(url) if status == "PUBLISHED" else None
            if status == "PUBLISHED" and not video:
                continue
            if video and (self.root / "receipts" / (video + ".json")).exists():
                continue
            key = video or run
            ready = self.root / "ready" / (key + ".jpg")
            if not ready.exists():
                ready = self.root / "ready" / (run + ".jpg")
            result.append(dict(run=run, video=video, title=script["title"], topic=script.get("topic"),
                               summary=str(script.get("description", ""))[:500],
                               chapters=[ch.get("chapter_title") for ch in script["chapters"]],
                               artwork=ready.name if ready.exists() else None))
        return result

    def find(self, key):
        return next((j for j in self.jobs() if key and key in {j["video"], j["run"]}), None)

    def blocked(self):
        marker = self.root / "permission-denied.txt"
        return marker.exists() and time.time() - marker.stat().st_mtime < 12 * 3600

    def flush(self):
        if self.blocked():
            return ["Waiting for YouTube thumbnail permission"]
        results = []
        for job in self.jobs():
            if job["video"] and job["artwork"]:
                results.append(self.apply(job["video"]))
        return results

    def generate_for_pending(self, logger: logging.Logger | None = None) -> list[str]:
        """Use local open-source AI (Qwen2.5-7B + Wikimedia/NASA/Pillow) to build pending thumbnails."""
        generated: list[str] = []
        for job in self.jobs():
            if job["artwork"]:
                continue
            path = generate_open_source_thumbnail(self.settings, job, logger=logger)
            if path:
                generated.append(str(path))
        return generated

    def stage(self, key, source):
        job = self.find(key)
        if not job or job["artwork"]:
            raise ValueError("No matching long-form job awaiting artwork")
        run = job["run"]
        with acquire_pipeline_lock(self.root / "locks" / run, wait_sec=0):
            path = self.root / "ready" / (run + ".jpg")
            if path.exists():
                raise ValueError("Artwork already exists")
            encode_image(source, path)
            return path

    def apply(self, key):
        job = self.find(key)
        if not job:
            return "No pending documentary"
        if not job["video"] or not job["artwork"]:
            return "Awaiting publication or artwork"
        video = job["video"]
        with acquire_pipeline_lock(self.root / "locks" / job["run"], wait_sec=0):
            receipt = self.root / "receipts" / (video + ".json")
            if receipt.exists():
                return "Already applied"
            data = (self.root / "ready" / job["artwork"]).read_bytes()
            check_image(data)
            backup = self.root / "originals" / (video + ".jpg")
            if not backup.exists():
                atomic_write(backup, public_image(video))
            check_image(backup.read_bytes())
            try:
                response = set_thumbnail(self.settings, video, data)
            except RuntimeError as exc:
                if "HTTP 403, forbidden" in str(exc):
                    atomic_write(self.root / "permission-denied.txt", str(exc).encode())
                raise
            record = dict(video=video, run=job["run"], artwork=job["artwork"],
                          applied=datetime.now(timezone.utc).isoformat(),
                          sha256=hashlib.sha256(data).hexdigest(), response=response)
            atomic_write(receipt, json.dumps(record, indent=2).encode())
            (self.root / "permission-denied.txt").unlink(missing_ok=True)
            return "Thumbnail accepted for " + video

    def verify(self, video):
        if not re.fullmatch(r"[-\w]{11}", video, re.ASCII):
            raise ValueError("Invalid video ID")
        info = json.loads((self.root / "receipts" / (video + ".json")).read_text())
        raw = public_image(video)
        with Image.open(BytesIO(raw)) as current, Image.open(self.root / "ready" / info["artwork"]) as target:
            points = [(x,y) for x in range(5,1280,10) for y in range(5,720,10)]
            delta = sum(abs(a-b) for p in points for a,b in zip(current.getpixel(p), target.getpixel(p)))
        error = delta / (3 * len(points))
        if error > 12:
            raise RuntimeError(f"Public thumbnail still differs (mean error {error:.1f})")
        return f"Verified {video} on YouTube (mean pixel error {error:.1f}/255)"


def _thumb_font(size: int) -> ImageFont.FreeTypeFont:
    for candidate in ("impact.ttf", "segoeuib.ttf", "arialbd.ttf"):
        path = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts" / candidate
        if path.is_file():
            return ImageFont.truetype(str(path), size)
    return ImageFont.load_default()


def _design_thumbnail_concept(settings, job: dict) -> dict[str, str]:
    """Use local open-source Qwen2.5-7B to design a punchy high-CTR 2-4 word cover concept."""
    title = str(job.get("title", "Documentary"))
    chapters = ", ".join(str(c) for c in (job.get("chapters") or [])[:4])
    fallback_words = [w.upper() for w in re.findall(r"[A-Za-z0-9]+", title)[:4]]
    line1 = " ".join(fallback_words[:2]) or "INSIDE STORY"
    line2 = " ".join(fallback_words[2:4]) or "EXPLAINED"
    concept = {
        "line1": line1,
        "line2": line2,
        "query": str(job.get("topic") or title)[:60],
        "accent": "#FACC15",
    }
    base_url = getattr(settings, "ollama_base_url", "http://127.0.0.1:11434").replace("://localhost:", "://127.0.0.1:")
    model = getattr(settings, "ollama_model", "qwen2.5:7b")
    try:
        resp = requests.post(
            f"{base_url}/api/generate",
            json={
                "model": model,
                "stream": False,
                "format": "json",
                "keep_alive": "1m",
                "options": {"temperature": 0.4, "num_predict": 140},
                "prompt": (
                    f"Design a YouTube documentary thumbnail concept for:\nTitle: {title}\n"
                    f"Topic: {job.get('topic', '')}\nChapters: {chapters}\n"
                    "Return JSON with keys: line1 (1-2 uppercase words), line2 (1-2 uppercase words), "
                    "query (concise 2-4 word concrete visual photo search), accent (vivid hex like #FACC15 or #38BDF8)."
                ),
            },
            timeout=25,
        )
        resp.raise_for_status()
        raw = json.loads(resp.json().get("response", "{}"))
        if isinstance(raw, dict):
            l1 = " ".join(str(raw.get("line1", "")).upper().split()[:3])[:18]
            l2 = " ".join(str(raw.get("line2", "")).upper().split()[:3])[:18]
            q = " ".join(str(raw.get("query", "")).split()[:6])
            acc = str(raw.get("accent", "")).strip()
            if l1:
                concept["line1"] = l1
            if l2:
                concept["line2"] = l2
            if q:
                concept["query"] = q
            if re.fullmatch(r"#[0-9a-fA-F]{6}", acc):
                concept["accent"] = acc
    except Exception:
        pass
    return concept


def _fetch_open_source_cover_image(query: str) -> Image.Image | None:
    """Fetch a clean high-resolution public-domain/CC landscape image from Wikimedia or NASA."""
    headers = {"User-Agent": "ParallaxPulseMediaBot/1.0"}
    try:
        r = requests.get(
            "https://en.wikipedia.org/w/api.php",
            params={
                "action": "query",
                "generator": "search",
                "gsrsearch": query,
                "gsrlimit": 5,
                "prop": "pageimages",
                "piprop": "thumbnail",
                "pithumbsize": 1600,
                "format": "json",
            },
            headers=headers,
            timeout=6,
        )
        r.raise_for_status()
        for page in r.json().get("query", {}).get("pages", {}).values():
            thumb = page.get("thumbnail", {})
            url = str(thumb.get("source", ""))
            if not url or url.lower().endswith(".svg") or int(thumb.get("width", 0)) < 720:
                continue
            img_r = requests.get(url, headers=headers, timeout=8)
            img_r.raise_for_status()
            with Image.open(BytesIO(img_r.content)) as im:
                return im.convert("RGB")
    except Exception:
        pass

    try:
        nasa = requests.get(
            "https://images-api.nasa.gov/search",
            params={"q": query, "media_type": "image"},
            headers=headers,
            timeout=6,
        )
        nasa.raise_for_status()
        for item in nasa.json().get("collection", {}).get("items", [])[:4]:
            for link in item.get("links", []):
                href = str(link.get("href", ""))
                if href.lower().endswith((".jpg", ".jpeg", ".png")):
                    img_r = requests.get(href, headers=headers, timeout=8)
                    img_r.raise_for_status()
                    with Image.open(BytesIO(img_r.content)) as im:
                        return im.convert("RGB")
    except Exception:
        pass
    return None


def generate_open_source_thumbnail(settings, job: dict, logger: logging.Logger | None = None) -> Path | None:
    """Autonomously generate & stage a crisp 1280x720 thumbnail using local open-source AI."""
    queue = ThumbnailQueue(settings)
    concept = _design_thumbnail_concept(settings, job)
    bg_img = _fetch_open_source_cover_image(concept["query"]) or create_gradient_backdrop(
        1280, 720, "#070c1a", concept["accent"], "#1d4ed8"
    )
    from PIL import ImageOps
    canvas = ImageOps.fit(bg_img, (1280, 720), method=Image.Resampling.LANCZOS).convert("RGBA")

    # Left-heavy editorial dark gradient overlay so bold headline stays razor sharp
    scrim = Image.new("RGBA", (1280, 720), (0, 0, 0, 0))
    sd = ImageDraw.Draw(scrim)
    for x in range(1280):
        alpha = int(235 * max(0.0, 1.0 - (x / 920.0)) ** 1.15)
        sd.line((x, 0, x, 720), fill=(5, 9, 18, alpha))
    canvas = Image.alpha_composite(canvas, scrim).convert("RGB")

    d = ImageDraw.Draw(canvas)
    accent = concept["accent"]
    # 6%+ safe margins around bold condensed stacked headline on left half
    d.rectangle((78, 178, 176, 188), fill=accent)
    for size in (112, 98, 86, 74):
        f1 = _thumb_font(size)
        if f1.getlength(concept["line1"]) <= 640 and f1.getlength(concept["line2"]) <= 640:
            break
    d.text((78, 212), concept["line1"], font=f1, fill="#F8FAFC", anchor="lt", stroke_width=4, stroke_fill="#030712")
    d.text((78, 212 + int(size * 1.15)), concept["line2"], font=f1, fill=accent, anchor="lt", stroke_width=4, stroke_fill="#030712")

    art_dir = queue.root / "artwork"
    art_dir.mkdir(parents=True, exist_ok=True)
    png_path = art_dir / f"{job['run']}.png"
    canvas.save(png_path, format="PNG")
    staged = queue.stage(job["run"], png_path)
    if logger:
        logger.info("Generated open-source AI thumbnail for %s (%s / %s)", job["run"], concept["line1"], concept["line2"])
    return staged


def after_publish(settings, run_id, logger: logging.Logger):
    # The episode has already been marked PUBLISHED. Thumbnail issues must
    # never invalidate that receipt or send the video through the uploader again.
    try:
        queue = ThumbnailQueue(settings)
        if queue.blocked():
            logger.warning("Thumbnail queued until YouTube grants custom thumbnail permission")
            return
        job = queue.find(run_id)
        if job and not job["artwork"]:
            generate_open_source_thumbnail(settings, job, logger=logger)
        logger.info("Long-form artwork: %s", queue.apply(run_id))
    except Exception as e:
        logger.warning("Thumbnail deferred for %s (%s)", run_id, type(e).__name__)
