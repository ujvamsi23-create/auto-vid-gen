"""A separate path for free, original-sound comedy. No stock, TTS or background score."""
from __future__ import annotations

import re
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import requests

from src import original_sources as sources
from src.creator_clips import _digest
from src.film import encoder
from src.media_utils import USER_AGENT
from src.process_utils import hidden_subprocess_kwargs
from src.public_copy import has_production_text
from src.render_guardrails import audit_rendered_video, full_hd
from src.safety_filter import validate_package_safety

MODE = "original_comedy"


def _permitted_url(url):
    u = urlsplit(url)
    if u.scheme != "https" or u.username or u.password or u.port or u.query or u.fragment:
        return False
    if u.hostname == "archive.org" or re.fullmatch(r"(?:[a-z0-9-]+\.)+archive\.org", u.hostname or ""):
        return u.path.lower().endswith((".mp4", ".webm", ".mov"))
    if u.hostname == "upload.wikimedia.org":
        return u.path.startswith("/wikipedia/commons/") and u.path.lower().endswith((".webm", ".mp4"))
    return u.hostname in sources.PEERS and u.path.startswith("/download/") and u.path.endswith(".mp4")


def _download(url, size, path):
    if not 4096 <= size <= sources.MAX_SIZE:
        raise ValueError("Size outside download budget")
    origin = urlsplit(url).hostname
    for _ in range(4):
        if not _permitted_url(url):
            raise ValueError("Unexpected file host")
        host = urlsplit(url).hostname
        if origin != host and not (origin == "archive.org" and host.endswith(".archive.org")):
            raise ValueError("Cross-provider redirect")
        with requests.get(url, headers={"User-Agent": USER_AGENT, "Accept-Encoding": "identity"},
                          allow_redirects=False, stream=True, timeout=(6, 25)) as r:
            if r.is_redirect:
                url = urljoin(url, r.headers["Location"])
                continue
            if r.status_code != 200 or r.headers.get("Content-Type", "").split(";")[0] not in {
                    "video/mp4", "video/webm", "video/quicktime", "application/octet-stream"}:
                raise ValueError("Missing original file")
            with path.open("wb") as dst:
                for chunk in r.iter_content(256 * 1024):
                    if dst.tell() + len(chunk) > size:
                        raise ValueError("Larger than the listed master")
                    dst.write(chunk)
                if dst.tell() != size:
                    raise ValueError("Incomplete master")
            return
    raise ValueError("Too many file redirects")


def _probe(path):
    import av
    with path.open("rb") as handle:
        header = handle.read(12)
    if header[4:8] != b"ftyp" and not header.startswith(b"\x1aE\xdf\xa3"):
        raise ValueError("Unexpected container")
    with av.open(str(path), options={"protocol_whitelist": "file"}) as container:
        if len(container.streams.audio) != 1 or len(container.streams.video) != 1:
            raise ValueError("Expected the original picture and one live sound track")
        video = container.streams.video[0]
        audio = container.streams.audio[0]
        duration = (container.duration or 0) / av.time_base
        if (not full_hd(video.width, video.height) or max(video.width, video.height) > 4096
                or not 5 <= duration <= 600 or not 15 <= float(video.average_rate or 0) <= 65):
            raise ValueError("Unsupported resolution, duration or frame rate")
        if audio.duration and abs(float(audio.duration * audio.time_base) - duration) > 1.0:
            raise ValueError("Partial audio track")
        return video.width, video.height, duration, audio.codec_context.name


def _check_text(text):
    if has_production_text(text) or re.search(
            r"(?i)\b(?:https?|www|dot com|dot in|music credits?|video credits?|link in bio|"
            r"background music|original soundtrack|subscribe to|lyrics|singing)\b", text):
        raise ValueError("Possible link, credit, outro or music")
    validate_package_safety({"description": text})


def _review(path, seconds):
    """Keep transcripts local. Sample captions and check the last seconds more closely."""
    import cv2
    import numpy as np
    from faster_whisper import WhisperModel
    from rapidocr import RapidOCR

    model = WhisperModel("base", device="cpu", compute_type="int8", cpu_threads=2)
    # Give Whisper a separate mono analysis buffer. The master audio never enters this mix.
    sample = subprocess.run([encoder(), "-nostdin", "-loglevel", "error", "-protocol_whitelist", "file",
                             "-i", str(path), "-map", "0:a:0", "-vn", "-t", str(seconds),
                             "-ac", "1", "-ar", "16000", "-f", "f32le", "pipe:1"],
                            stdout=subprocess.PIPE, check=True, timeout=90, **hidden_subprocess_kwargs())
    pcm = np.frombuffer(sample.stdout, dtype="<f4")
    if len(pcm) < (seconds - .5) * 16000:
        raise ValueError("Incomplete audio")
    segments, _ = model.transcribe(pcm, beam_size=2, vad_filter=True, condition_on_previous_text=False)
    transcript = " ".join(s.text.strip() for s in segments)
    if not transcript.strip():
        raise ValueError("No recognizable original speech")
    _check_text(transcript)
    del model
    ocr = RapidOCR(params={"EngineConfig.onnxruntime.intra_op_num_threads": 2,
                           "EngineConfig.onnxruntime.inter_op_num_threads": 1,
                           "Det.limit_side_len": 640})
    stream = cv2.VideoCapture(str(path))
    try:
        times = set(range(0, int(seconds * 1000), 1000))
        times.update(range(max(0, int(seconds * 1000) - 5000), int(seconds * 1000) - 70, 250))
        last = None
        checked = 0
        for t in sorted(times):
            stream.set(cv2.CAP_PROP_POS_MSEC, t)
            ok, frame = stream.read()
            if not ok:
                if t > seconds * 1000 - 100:
                    continue
                raise ValueError("Unreadable frame")
            ratio = min(1.0, 980 / max(frame.shape[:2]))
            if ratio < 1:
                frame = cv2.resize(frame, None, fx=ratio, fy=ratio, interpolation=cv2.INTER_AREA)
            checked += 1
            if last is not None and np.array_equal(frame, last):
                continue
            last = frame
            result = ocr(frame)
            lines = list(result.txts or [])
            _check_text(" ".join(lines))
            if has_production_text("".join(lines).replace(" ", "")):
                raise ValueError("On-screen URL")
    finally:
        stream.release()
    return {"speech_checked": True, "frames_checked": checked}


def _encode(source, target, kind, probe):
    w, h, seconds, codec = probe
    short = kind == "clip_short"
    dest_w, dest_h = (1080, 1920) if short else (1920, 1080)
    ff = encoder()
    filters = (f"scale={dest_w}:{dest_h}:force_original_aspect_ratio=decrease:force_divisible_by=2,"
               f"pad={dest_w}:{dest_h}:(ow-iw)/2:(oh-ih)/2:black,setsar=1")
    audio = ["-c:a", "copy"] if codec == "aac" else ["-c:a", "aac", "-b:a", "256k"]
    cmd = [ff, "-nostdin", "-loglevel", "error", "-xerror", "-y", "-protocol_whitelist", "file",
           "-threads", "2", "-i", str(source), "-map", "0:v:0", "-map", "0:a:0",
           "-map_metadata", "-1", "-map_chapters", "-1", "-vf", filters,
           "-c:v", "libx264", "-threads", "3", "-preset", "veryfast", "-crf", "16",
           "-pix_fmt", "yuv420p", *audio, "-movflags", "+faststart", str(target)]
    subprocess.run(cmd, check=True, timeout=max(480, seconds * 16), **hidden_subprocess_kwargs())
    result = audit_rendered_video(target, dest_w, dest_h, ff, min_duration_sec=seconds-.3)
    if abs(result["duration_sec"] - seconds) > .35:
        raise ValueError("Unexpected change in clip duration")
    return {**result, "sound": "source", "audio_codec": codec, "audio_copy": codec == "aac"}


def _duplicate(db, value):
    with db._connect() as cx:
        return bool(cx.execute("SELECT 1 FROM episodes WHERE instr(script_json, ?) > 0 LIMIT 1",
                               (value,)).fetchone())


def _eligible(row):
    if (not isinstance(row.get("views"), int) or row["views"] < sources.MIN_VIEWS
            or not sources._recent(row["published"], datetime.now(timezone.utc))
            or not sources.release(row["declaration"]) or not row.get("master")):
        return False
    sources._clean(row["title"])
    sources._clean(row["creator"])
    if row.get("channel"):
        return (row["creator"] == sources.CREATORS.get(row["channel"]) and
                sources._linked(row) == row and bool(re.fullmatch(r"[A-Za-z0-9_-]{11}", row["video_id"])))
    if row["provider"] != "peertube" or not re.fullmatch(sources.UUID, row["video_id"]):
        return False
    if row["master"] not in {host + "/" + row["video_id"] for host in sources.PEERS}:
        return False
    return True


def _make_package(row, master_hash, video_hash, review, kind):
    short = kind == "clip_short"
    proof = {"release": row, "license": sources.CC0, "sha256": master_hash,
             "output_sha256": video_hash, "review": review}
    package = {"mode": MODE, "genre": "comedy", "format": "9:16" if short else "16:9",
               "title": row["title"], "topic": row["creator"] + " — " + row["title"],
               "description": "Original performance by " + row["creator"] + ".",
               "hashtags": ["#Comedy"] + (["#Shorts"] if short else []), "original_recording": proof}
    validate_package_safety(package)
    return package


def release_issue(package, video=None, data_dir=None):
    """Repeat at submission and replay. Never submit a different file with the same clearance."""
    try:
        proof = package["original_recording"]
        row = proof["release"]
        check = proof["review"]
        if (not _eligible(row) or proof["license"] != sources.CC0
                or not re.fullmatch("[0-9a-f]{64}", proof["sha256"])
                or not re.fullmatch("[0-9a-f]{64}", proof["output_sha256"])
                or check["sound"] != "source" or not check["speech_checked"] or check["frames_checked"] < 1
                or not full_hd(check["width"], check["height"]) or check["mean_volume_db"] < -45
                or package.get("narration") or package["title"] != row["title"]):
            return "Original recording lacks verified release, picture or audio"
        if video is not None and _digest(Path(video)) != proof["output_sha256"]:
            return "Original recording no longer matches its release"
        if data_dir is not None:
            import json
            saved = Path(data_dir) / "creator_clips" / ("release-" + proof["sha256"] + ".json")
            if json.loads(saved.read_text(encoding="utf-8")) != proof:
                return "Original recording clearance has changed"
    except (TypeError, KeyError, AttributeError, ValueError, OSError, OverflowError):
        return "Incomplete original recording evidence"
    return ""


def prepare(settings, db, kind, output, logger):
    """A missed slot is a normal result. Never substitute a narrated job."""
    root = settings.data_dir / "creator_clips"
    scan = sources.discover(root, logger)
    logger.info("Original comedy scan: %d creator posts, %d possible releases, %d providers unavailable",
                sum(scan.get("creator_counts", {}).values()), len(scan["eligible"]), len(scan["unavailable"]))
    output.parent.mkdir(parents=True, exist_ok=True)
    for row in scan["eligible"]:
        try:
            if not _eligible(row) or _duplicate(db, row["video_id"]) or _duplicate(db, row["master"]):
                continue
            if db.is_duplicate_topic(row["creator"] + " — " + row["title"]):
                continue
            validate_package_safety({"title": row["title"], "description": row["creator"]})
            url, size = sources.resolve(row)
            with tempfile.TemporaryDirectory(dir=output.parent) as td:
                master, target = Path(td) / "master", Path(td) / "out.mp4"
                _download(url, size, master)
                digest = _digest(master)
                if _duplicate(db, digest):
                    continue
                probe = _probe(master)
                w, h, seconds, _ = probe
                is_short = seconds <= (180 if h >= w else 60)
                if (kind == "clip_short") != is_short:
                    continue
                review = _review(master, seconds)
                review.update(_encode(master, target, kind, probe))
                pkg = _make_package(row, digest, _digest(target), review, kind)
                if release_issue(pkg, target):
                    raise ValueError("Incomplete review")
                sources.save(root / ("release-" + digest + ".json"), pkg["original_recording"])
                target.replace(output)
                return pkg
        except Exception as exc:
            logger.warning("Rejected original candidate %s (%s)", row.get("video_id"), type(exc).__name__)
    return None
