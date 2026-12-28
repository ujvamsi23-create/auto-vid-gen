"""Shared continuous neural TTS (WordBoundary) and public Wikimedia visual fetcher."""

from __future__ import annotations

import asyncio
import json
import math
import re
import subprocess
import time
import wave
from dataclasses import dataclass
from pathlib import Path

import requests
from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont, ImageOps
import numpy as np

from src.process_utils import hidden_subprocess_kwargs
from src.render_guardrails import compute_framing_plan, score_clip_alignment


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
    word_timings: tuple[tuple[str, float, float], ...] = ()


def _group_word_beats(
    words: list[tuple[str, float, float]],
    total_duration: float,
    words_per_beat: int,
) -> list[tuple[str, float, float, tuple[tuple[str, float, float], ...]]]:
    """Group word-level timestamps into gapless sequential caption intervals with word timings."""
    if not words:
        return []
    beats: list[tuple[str, float, float, tuple[tuple[str, float, float], ...]]] = []
    for i in range(0, len(words), words_per_beat):
        chunk = words[i : i + words_per_beat]
        text = " ".join(w[0] for w in chunk)
        start = 0.0 if i == 0 else chunk[0][1]
        if i + words_per_beat < len(words):
            end = words[i + words_per_beat][1]
        else:
            end = total_duration
        s_clamped = max(0.0, start)
        e_clamped = max(s_clamped + 0.12, end)
        w_items = tuple(
            (w[0], max(s_clamped, float(w[1])), min(e_clamped, max(float(w[2]), float(w[1]) + 0.05)))
            for w in chunk
        )
        beats.append((text, s_clamped, e_clamped, w_items))
    return beats


def _group_word_boundaries(
    words: list[tuple[str, float, float]],
    total_duration: float,
    words_per_beat: int,
) -> list[tuple[str, float, float]]:
    """Group word-level timestamps into gapless sequential caption intervals."""
    return [(t, s, e) for t, s, e, _ in _group_word_beats(words, total_duration, words_per_beat)]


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


def _polish_tts_text(text: str) -> str:
    """Normalize punctuation and pauses so neural TTS speaks with natural cadence."""
    cleaned = re.sub(r"\s*[—–]\s*", ", ", str(text or ""))
    cleaned = re.sub(r"\(([^)]+)\)", r", \1,", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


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
    full_text = _polish_tts_text(full_text)
    wav_path = root / out_wav_name
    mp3_path = root / f"{out_wav_name}.mp3"
    words: list[tuple[str, float, float]] = []

    used_edge = False
    last_exc: Exception | None = None
    for edge_try in range(3):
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
                    **hidden_subprocess_kwargs(),
                )
                used_edge = True
                break
        except Exception as exc:
            last_exc = exc
            time.sleep(1.2 * (edge_try + 1))
    if not used_edge and last_exc is not None:
        print(f"Continuous edge-tts unavailable ({last_exc}); falling back to continuous Windows speech.")

    if not used_edge:
        (root / "full_text.txt").write_text(full_text, encoding="utf-8")
        subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", SPEECH_FALLBACK],
            cwd=root,
            check=True,
            **hidden_subprocess_kwargs(),
        )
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
            **hidden_subprocess_kwargs(),
        )

    with wave.open(str(wav_path), "rb") as w:
        total_duration = w.getnframes() / float(w.getframerate())
    total_frames = max(1, int(math.ceil(total_duration * fps)))

    raw_beats = _group_word_beats(words, total_duration=total_duration, words_per_beat=words_per_beat)
    if not raw_beats:
        # Proportional fallback when WordBoundary tokens are absent (e.g., offline SAPI5 fallback)
        all_words = full_text.split()
        chunks = [" ".join(all_words[i : i + words_per_beat]) for i in range(0, len(all_words), words_per_beat)] or [full_text]
        total_chars = max(1, sum(len(c) for c in chunks))
        cursor = 0.0
        for ch in chunks:
            dur = total_duration * (len(ch) / total_chars)
            ch_words = ch.split() or [ch]
            wd = dur / len(ch_words)
            w_items = tuple((cw, cursor + wi * wd, cursor + (wi + 1) * wd) for wi, cw in enumerate(ch_words))
            raw_beats.append((ch, cursor, cursor + dur, w_items))
            cursor += dur

    # Allocate exact integer frames summing strictly to total_frames (zero drift!)
    timed_beats: list[TimedBeat] = []
    assigned_frames = 0
    for idx, (b_text, start_s, end_s, w_items) in enumerate(raw_beats):
        if idx == len(raw_beats) - 1:
            frames = max(1, total_frames - assigned_frames)
        else:
            target_end_frame = min(total_frames - (len(raw_beats) - 1 - idx), int(round(end_s * fps)))
            frames = max(1, target_end_frame - assigned_frames)
        assigned_frames += frames
        timed_beats.append(
            TimedBeat(
                text=b_text,
                start_sec=start_s,
                end_sec=end_s,
                frame_count=frames,
                word_timings=w_items,
            )
        )

    return wav_path, timed_beats, total_duration


def fit_visual_with_ambient_blur(rgb: Image.Image, target_w: int, target_h: int) -> Image.Image:
    """Prevent excessive zoom-crop distortion by preserving wide/tall subjects inside frosted blur."""
    plan = compute_framing_plan(rgb.width, rgb.height, target_w, target_h)
    if plan.mode == "cover":
        return ImageOps.fit(rgb, (target_w, target_h), method=Image.Resampling.BILINEAR)
    bg = ImageOps.fit(rgb, (target_w, target_h), method=Image.Resampling.BILINEAR).filter(ImageFilter.GaussianBlur(28))
    bg = ImageEnhance.Brightness(bg).enhance(0.56)
    fg = ImageOps.contain(rgb, (int(target_w * 0.96), int(target_h * 0.90)), method=Image.Resampling.BILINEAR)
    bg.paste(fg, ((target_w - fg.width) // 2, (target_h - fg.height) // 2))
    return bg


def fetch_public_visuals(
    queries: list[str],
    out_dir: Path,
    target_width: int,
    target_height: int,
    max_images: int = 8,
) -> list[Path]:
    """Fetch aligned public-domain/CC Wikimedia images and frame cleanly without cropping subjects."""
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
                    "gsrlimit": 8,
                    "prop": "pageimages",
                    "piprop": "thumbnail",
                    "pithumbsize": 1600,
                    "format": "json",
                },
                headers=headers,
                timeout=5,
            )
            resp.raise_for_status()
            pages = list(resp.json().get("query", {}).get("pages", {}).values())
            pages.sort(key=lambda pg: score_clip_alignment(q, str(pg.get("title", ""))), reverse=True)
            for page in pages:
                if len(saved) >= max_images:
                    break
                page_title = str(page.get("title", ""))
                if score_clip_alignment(q, page_title) < 0.15 and len(saved) >= 2:
                    continue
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
                        if rgb.width < 320 or rgb.height < 240:
                            continue
                        fitted = fit_visual_with_ambient_blur(rgb, scale_w, scale_h)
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
    """Return a smooth ease-in-out zoomed/panned frame from a pre-scaled 1.18x image."""
    ow, oh = oversized_img.size
    linear_t = max(0.0, min(1.0, progress))
    t = 0.5 - 0.5 * math.cos(math.pi * linear_t)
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


def _hex_to_rgb(hex_color: str) -> tuple[int, int, int]:
    cleaned = hex_color.strip().lstrip("#")
    if len(cleaned) != 6:
        return (10, 20, 38)
    return int(cleaned[0:2], 16), int(cleaned[2:4], 16), int(cleaned[4:6], 16)


def create_gradient_backdrop(width: int, height: int, bg_hex: str, accent_hex: str, secondary_hex: str = "") -> Image.Image:
    """Create a rich atmospheric gradient canvas with subtle radial glow for studio-grade frames."""
    bg = np.array(_hex_to_rgb(bg_hex), dtype=np.float32)
    acc = np.array(_hex_to_rgb(accent_hex), dtype=np.float32)
    sec = np.array(_hex_to_rgb(secondary_hex or accent_hex), dtype=np.float32)

    y_lin = np.linspace(0.0, 1.0, height, dtype=np.float32)[:, None]
    x_lin = np.linspace(0.0, 1.0, width, dtype=np.float32)[None, :]

    # Deep vertical vignette + soft atmospheric color blooms in opposite corners
    top_glow = np.exp(-(((x_lin - 0.82) ** 2) * 3.8 + ((y_lin - 0.16) ** 2) * 4.2))
    bottom_glow = np.exp(-(((x_lin - 0.18) ** 2) * 3.2 + ((y_lin - 0.84) ** 2) * 3.6))
    depth_shade = 0.78 + 0.22 * np.sin(y_lin * math.pi)

    canvas = (
        bg[None, None, :] * depth_shade[:, :, None]
        + acc[None, None, :] * (top_glow[:, :, None] * 0.14)
        + sec[None, None, :] * (bottom_glow[:, :, None] * 0.09)
    )
    arr = np.clip(canvas, 0, 255).astype(np.uint8)
    return Image.fromarray(arr)


def blend_crossfade(
    prev_img: Image.Image | None,
    curr_img: Image.Image,
    frame_in_slot: int,
    transition_frames: int = 8,
) -> Image.Image:
    """Smoothly crossfade from previous photo into current photo over transition_frames."""
    if prev_img is None or prev_img.size != curr_img.size or frame_in_slot >= transition_frames:
        return curr_img
    alpha = (frame_in_slot + 1) / float(max(1, transition_frames))
    return Image.blend(prev_img, curr_img, alpha=alpha)


def draw_audio_visualizer(
    d: ImageDraw.ImageDraw,
    x0: int,
    y_mid: int,
    width: int,
    bar_count: int,
    t_sec: float,
    accent_hex: str,
    secondary_hex: str,
    max_half_height: int = 20,
) -> None:
    """Draw a sleek animated acoustic waveform strip matching the voice rhythm."""
    if bar_count <= 0 or width <= 0:
        return
    step = width / float(bar_count)
    bar_w = max(3, int(step * 0.56))
    for i in range(bar_count):
        wave_val = 0.5 + 0.5 * math.sin(t_sec * 7.5 + i * 0.65) * math.cos(t_sec * 3.1 - i * 0.32)
        half_h = max(3, int(3 + (max_half_height - 3) * wave_val))
        bx = int(x0 + i * step)
        col = accent_hex if i % 3 != 0 else secondary_hex
        d.rounded_rectangle((bx, y_mid - half_h, bx + bar_w, y_mid + half_h), max(1, bar_w // 2), fill=col)


def draw_karaoke_caption(
    d: ImageDraw.ImageDraw,
    beat: TimedBeat,
    t_sec: float,
    box_x: int,
    box_y: int,
    max_width: int,
    max_lines: int,
    start_size: int,
    min_size: int,
    line_spacing: float,
    font_fn,
    active_hex: str,
    spoken_hex: str,
    upcoming_hex: str,
    center: bool = False,
) -> None:
    """Render wrapped caption text with crisp word-by-word karaoke highlighting."""
    raw_words = beat.text.split()
    if not raw_words:
        return
    if len(beat.word_timings) == len(raw_words):
        word_items = list(beat.word_timings)
    else:
        span = max(0.2, beat.end_sec - beat.start_sec) / len(raw_words)
        word_items = [(w, beat.start_sec + i * span, beat.start_sec + (i + 1) * span) for i, w in enumerate(raw_words)]

    chosen_size = min_size
    wrapped_rows: list[list[tuple[str, float, float]]] = []
    for sz in range(start_size, min_size - 1, -2):
        f = font_fn(sz)
        rows: list[list[tuple[str, float, float]]] = []
        cur_row: list[tuple[str, float, float]] = []
        cur_text = ""
        for item in word_items:
            cand = f"{cur_text} {item[0]}".strip()
            if cur_row and f.getlength(cand) > max_width:
                rows.append(cur_row)
                cur_row = [item]
                cur_text = item[0]
            else:
                cur_row.append(item)
                cur_text = cand
        if cur_row:
            rows.append(cur_row)
        if len(rows) <= max_lines and all(f.getlength(" ".join(x[0] for x in r)) <= max_width for r in rows):
            chosen_size = sz
            wrapped_rows = rows
            break
    if not wrapped_rows:
        wrapped_rows = [word_items]

    f = font_fn(chosen_size)
    space_w = f.getlength(" ")
    for li, row in enumerate(wrapped_rows[:max_lines]):
        row_str = " ".join(w[0] for w in row)
        row_w = f.getlength(row_str)
        cursor_x = (box_x + (max_width - row_w) / 2.0) if center else float(box_x)
        y_pos = box_y + li * chosen_size * line_spacing
        for wi, (w_txt, ws, we) in enumerate(row):
            w_width = f.getlength(w_txt)
            is_active = ws <= t_sec <= we
            if is_active:
                color = active_hex
                d.rounded_rectangle(
                    (cursor_x - 6, y_pos - 4, cursor_x + w_width + 6, y_pos + chosen_size * 1.12),
                    8,
                    outline=active_hex,
                    width=2,
                )
            elif t_sec > we:
                color = spoken_hex
            else:
                color = upcoming_hex
            d.text((cursor_x, y_pos), w_txt, font=f, fill=color, anchor="lt")
            cursor_x += w_width + (space_w if wi < len(row) - 1 else 0.0)
