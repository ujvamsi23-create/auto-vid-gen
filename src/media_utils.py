"""Shared continuous neural TTS (WordBoundary) and public Wikimedia visual fetcher."""

from __future__ import annotations

import asyncio
import json
import math
import subprocess
import wave
from dataclasses import dataclass
from pathlib import Path

import requests
from PIL import Image, ImageOps


USER_AGENT = "ParallaxPulseMediaBot/1.0 (+https://github.com/ujvamsi23-create/auto-vid-gen)"

SPEECH_FALLBACK = r"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Speech
$v = New-Object System.Speech.Synthesis.SpeechSynthesizer
$v.Rate = 1
$v.SetOutputToWaveFile((Join-Path $pwd "voice_raw.wav"))
$v.Speak((Get-Content -Raw -Encoding UTF8 full_text.txt))
$v.SetOutputToNull()
$v.Dispose()
"""


@dataclass
class TimedBeat:
    """One synchronized caption beat mapped to exact frame counts."""

    text: str
    start_sec: float
    end_sec: float
    frame_count: int


def _group_word_boundaries(
    words: list[tuple[str, float, float]],
    total_duration: float,
    words_per_beat: int,
) -> list[tuple[str, float, float]]:
    """Group word-level timestamps into gapless sequential caption intervals."""
    if not words:
        return []
    beats: list[tuple[str, float, float]] = []
    for i in range(0, len(words), words_per_beat):
        chunk = words[i : i + words_per_beat]
        text = " ".join(w[0] for w in chunk)
        start = 0.0 if i == 0 else chunk[0][1]
        if i + words_per_beat < len(words):
            end = words[i + words_per_beat][1]
        else:
            end = total_duration
        beats.append((text, max(0.0, start), max(start + 0.12, end)))
    return beats


async def _edge_stream_with_boundaries(
    text: str,
    out_mp3: Path,
    voice: str,
    rate: str,
) -> list[tuple[str, float, float]]:
    import edge_tts

    comm = edge_tts.Communicate(text=text, voice=voice, rate=rate, boundary="WordBoundary")
    words: list[tuple[str, float, float]] = []
    with out_mp3.open("wb") as f:
        async for chunk in comm.stream():
            if chunk["type"] == "audio":
                f.write(chunk["data"])
            elif chunk["type"] == "WordBoundary":
                token = str(chunk.get("text", "")).strip()
                if token:
                    start_s = float(chunk["offset"]) / 10_000_000.0
                    dur_s = float(chunk.get("duration", 0)) / 10_000_000.0
                    words.append((token, start_s, start_s + dur_s))
    return words


def synthesize_continuous_speech(
    *,
    full_text: str,
    root: Path,
    ffmpeg: str,
    voice: str,
    rate: str,
    fps: int,
    words_per_beat: int,
    out_wav_name: str = "voice.wav",
) -> tuple[Path, list[TimedBeat], float]:
    """Synthesize continuous full-sentence audio with zero inter-line gaps and exact caption timings."""
    wav_path = root / out_wav_name
    mp3_path = root / f"{out_wav_name}.mp3"
    words: list[tuple[str, float, float]] = []

    used_edge = False
    try:
        words = asyncio.run(_edge_stream_with_boundaries(full_text, mp3_path, voice=voice, rate=rate))
        if mp3_path.exists() and mp3_path.stat().st_size > 512:
            subprocess.run(
                [
                    ffmpeg,
                    "-y",
                    "-loglevel",
                    "error",
                    "-i",
                    str(mp3_path),
                    "-ar",
                    "48000",
                    "-ac",
                    "1",
                    "-c:a",
                    "pcm_s16le",
                    str(wav_path),
                ],
                check=True,
            )
            used_edge = True
    except Exception as exc:
        print(f"Continuous edge-tts unavailable ({exc}); falling back to continuous Windows speech.")

    if not used_edge:
        (root / "full_text.txt").write_text(full_text, encoding="utf-8")
        subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", SPEECH_FALLBACK], cwd=root, check=True)
        subprocess.run(
            [
                ffmpeg,
                "-y",
                "-loglevel",
                "error",
                "-i",
                str(root / "voice_raw.wav"),
                "-ar",
                "48000",
                "-ac",
                "1",
                "-c:a",
                "pcm_s16le",
                str(wav_path),
            ],
            check=True,
        )

    with wave.open(str(wav_path), "rb") as w:
        total_duration = w.getnframes() / float(w.getframerate())
    total_frames = max(1, int(math.ceil(total_duration * fps)))

    raw_beats = _group_word_boundaries(words, total_duration=total_duration, words_per_beat=words_per_beat)
    if not raw_beats:
        # Proportional fallback when WordBoundary tokens are absent (e.g., offline SAPI5 fallback)
        all_words = full_text.split()
        chunks = [" ".join(all_words[i : i + words_per_beat]) for i in range(0, len(all_words), words_per_beat)] or [full_text]
        total_chars = max(1, sum(len(c) for c in chunks))
        cursor = 0.0
        for ch in chunks:
            dur = total_duration * (len(ch) / total_chars)
            raw_beats.append((ch, cursor, cursor + dur))
            cursor += dur

    # Allocate exact integer frames summing strictly to total_frames (zero drift!)
    timed_beats: list[TimedBeat] = []
    assigned_frames = 0
    for idx, (b_text, start_s, end_s) in enumerate(raw_beats):
        if idx == len(raw_beats) - 1:
            frames = max(1, total_frames - assigned_frames)
        else:
            target_end_frame = min(total_frames - (len(raw_beats) - 1 - idx), int(round(end_s * fps)))
            frames = max(1, target_end_frame - assigned_frames)
        assigned_frames += frames
        timed_beats.append(TimedBeat(text=b_text, start_sec=start_s, end_sec=end_s, frame_count=frames))

    return wav_path, timed_beats, total_duration


def fetch_public_visuals(
    queries: list[str],
    out_dir: Path,
    target_width: int,
    target_height: int,
    max_images: int = 8,
) -> list[Path]:
    """Fetch public-domain/CC Wikimedia images via Wikipedia pageimages API and pre-scale for Ken Burns."""
    out_dir.mkdir(parents=True, exist_ok=True)
    headers = {"User-Agent": USER_AGENT}
    seen_urls: set[str] = set()
    saved: list[Path] = []
    scale_w = int(target_width * 1.18)
    scale_h = int(target_height * 1.18)

    for query in queries:
        if len(saved) >= max_images:
            break
        q = " ".join(str(query).split())[:80]
        if not q:
            continue
        try:
            resp = requests.get(
                "https://en.wikipedia.org/w/api.php",
                params={
                    "action": "query",
                    "generator": "search",
                    "gsrsearch": q,
                    "gsrlimit": 6,
                    "prop": "pageimages",
                    "piprop": "thumbnail",
                    "pithumbsize": 1280,
                    "format": "json",
                },
                headers=headers,
                timeout=5,
            )
            resp.raise_for_status()
            pages = resp.json().get("query", {}).get("pages", {})
            for page in pages.values():
                if len(saved) >= max_images:
                    break
                thumb = page.get("thumbnail", {})
                img_url = str(thumb.get("source", ""))
                if not img_url or img_url in seen_urls or img_url.lower().endswith(".svg"):
                    continue
                if int(thumb.get("width", 0)) < 480:
                    continue
                seen_urls.add(img_url)
                try:
                    img_resp = requests.get(img_url, headers=headers, timeout=6)
                    img_resp.raise_for_status()
                    raw_path = out_dir / f"raw_{len(saved):02d}.bin"
                    raw_path.write_bytes(img_resp.content)
                    with Image.open(raw_path) as im:
                        rgb = im.convert("RGB")
                        fitted = ImageOps.fit(rgb, (scale_w, scale_h), method=Image.Resampling.BILINEAR)
                        clean_path = out_dir / f"stage_{len(saved):02d}.jpg"
                        fitted.save(clean_path, format="JPEG", quality=90)
                        saved.append(clean_path)
                    raw_path.unlink(missing_ok=True)
                except Exception:
                    continue
        except Exception:
            continue
    return saved


def ken_burns_crop(
    oversized_img: Image.Image,
    target_w: int,
    target_h: int,
    progress: float,
    variant: int = 0,
) -> Image.Image:
    """Return a smooth zoomed/panned frame from a pre-scaled 1.18x image."""
    ow, oh = oversized_img.size
    t = max(0.0, min(1.0, progress))
    mode = variant % 4
    if mode == 0:  # Slow zoom in
        zoom = 1.0 + 0.14 * t
        px, py = 0.5, 0.5
    elif mode == 1:  # Slow zoom out
        zoom = 1.14 - 0.14 * t
        px, py = 0.5, 0.5
    elif mode == 2:  # Pan left -> right
        zoom = 1.10
        px, py = 0.25 + 0.5 * t, 0.5
    else:  # Pan top -> bottom + gentle zoom
        zoom = 1.08 + 0.06 * t
        px, py = 0.5, 0.3 + 0.4 * t

    crop_w = max(100, min(ow, int(ow / zoom)))
    crop_h = max(100, min(oh, int(oh / zoom)))
    x0 = int((ow - crop_w) * px)
    y0 = int((oh - crop_h) * py)
    cropped = oversized_img.crop((x0, y0, x0 + crop_w, y0 + crop_h))
    return cropped.resize((target_w, target_h), Image.Resampling.BILINEAR)
