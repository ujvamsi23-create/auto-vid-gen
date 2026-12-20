"""16:9 (1920x1080) horizontal documentary renderer with neural TTS, chapter cards, and timestamps."""

from __future__ import annotations

import asyncio
import io
import json
import math
import os
import re
import shutil
import subprocess
import tempfile
import wave
from functools import lru_cache
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont

from src.config import Settings


FPS = 24
WIDTH = 1920
HEIGHT = 1080

DOC_THEMES = {
    "geopolitics": ("#080f1d", "#38bdf8", "#f59e0b", "#94a3b8", "GEOPOLITICS"),
    "current_affairs": ("#0b111e", "#2dd4bf", "#fb7185", "#94a3b8", "WORLD AFFAIRS"),
    "history": ("#130f0c", "#fbbf24", "#ea580c", "#b8a898", "WORLD HISTORY"),
}

SPEECH_FALLBACK = r"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Speech
$v = New-Object System.Speech.Synthesis.SpeechSynthesizer
$v.Rate = 0
$i = 0
foreach ($line in (Get-Content -Raw -Encoding UTF8 lines.json | ConvertFrom-Json)) {
    $v.SetOutputToWaveFile((Join-Path $pwd "$i.wav"))
    $v.Speak([string]$line)
    $v.SetOutputToNull()
    $i++
}
$v.Dispose()
"""


@lru_cache(None)
def _font(size: int, bold: bool = True) -> ImageFont.FreeTypeFont:
    name = "segoeuib.ttf" if bold else "segoeui.ttf"
    return ImageFont.truetype(str(Path(os.environ["WINDIR"]) / "Fonts" / name), size)


def _wrap(text: str, size: int, max_width: int, bold: bool = True) -> list[str]:
    f = _font(size, bold=bold)
    lines: list[str] = []
    for paragraph in text.splitlines():
        line = ""
        for word in paragraph.split():
            candidate = f"{line} {word}".strip()
            if line and f.getlength(candidate) > max_width:
                lines.append(line)
                line = word
            else:
                line = candidate
        if line:
            lines.append(line)
    return lines or [""]


def _fmt_chapter_ts(seconds: float) -> str:
    total = max(0, int(seconds))
    mins, secs = divmod(total, 60)
    hours, mins = divmod(mins, 60)
    if hours > 0:
        return f"{hours:02d}:{mins:02d}:{secs:02d}"
    return f"{mins:02d}:{secs:02d}"


async def _edge_synth_batch(lines: list[str], root: Path, voice: str, rate: str = "+2%") -> None:
    import edge_tts

    sem = asyncio.Semaphore(4)

    async def _one(idx: int, text: str) -> None:
        async with sem:
            comm = edge_tts.Communicate(text=text, voice=voice, rate=rate)
            await comm.save(str(root / f"{idx}.mp3"))

    await asyncio.gather(*(_one(i, line) for i, line in enumerate(lines)))


def _synthesize_segments(lines: list[str], root: Path, ffmpeg: str, voice: str) -> None:
    try:
        asyncio.run(_edge_synth_batch(lines, root, voice=voice))
        for i in range(len(lines)):
            subprocess.run(
                [
                    ffmpeg,
                    "-y",
                    "-loglevel",
                    "error",
                    "-i",
                    str(root / f"{i}.mp3"),
                    "-ar",
                    "48000",
                    "-ac",
                    "1",
                    "-c:a",
                    "pcm_s16le",
                    str(root / f"{i}.wav"),
                ],
                check=True,
            )
        return
    except Exception as exc:
        print(f"Long-form edge-tts fallback ({exc}); using System.Speech.")

    (root / "lines.json").write_text(json.dumps(lines), encoding="utf-8")
    subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", SPEECH_FALLBACK], cwd=root, check=True)


def _draw_static_chapter_base(
    package: dict[str, Any],
    chapter: dict[str, Any],
    total_chapters: int,
    caption: str,
    active_bullet_idx: int,
) -> Image.Image:
    genre = str(package.get("genre", "geopolitics")).lower()
    bg, accent, secondary, dim, genre_label = DOC_THEMES.get(genre, DOC_THEMES["geopolitics"])
    brand = os.getenv("CHANNEL_NAME", "Parallax Pulse").strip().upper()
    ch_num = int(chapter["chapter_number"])
    region = str(chapter.get("region_label") or package.get("region_hint") or "GLOBAL").upper()
    source_name = str(package.get("source_name") or "PUBLIC DATA").upper()

    img = Image.new("RGB", (WIDTH, HEIGHT), bg)
    d = ImageDraw.Draw(img)

    # Subtle editorial map grid
    for gx in range(80, WIDTH, 120):
        d.line((gx, 95, gx, 830), fill="#121d33", width=1)
    for gy in range(110, 830, 120):
        d.line((80, gy, WIDTH - 80, gy), fill="#121d33", width=1)

    # Top header bar
    d.rectangle((0, 0, WIDTH, 86), fill="#050914")
    d.text((80, 43), f"{brand}   |   {genre_label}", font=_font(26), fill=accent, anchor="lm")
    d.text((WIDTH // 2, 43), f"REGION: {region}", font=_font(24), fill=secondary, anchor="mm")
    d.text((WIDTH - 80, 43), f"CHAPTER {ch_num:02d} / {total_chapters:02d}", font=_font(24), fill=dim, anchor="rm")
    d.line((0, 86, WIDTH, 86), fill="#1f2f4d", width=2)

    # Left editorial panel: Documentary title, chapter heading, and bullet cards
    d.text((85, 130), str(package["title"])[:74], font=_font(26, bold=False), fill=dim, anchor="lt")
    ch_rows = _wrap(chapter["chapter_title"], 52, 980)
    y_cursor = 175
    for row in ch_rows[:2]:
        d.text((85, y_cursor), row, font=_font(52), fill="#f8fafc", anchor="lt")
        y_cursor += 64

    d.line((85, y_cursor + 12, 520, y_cursor + 12), fill=accent, width=4)
    y_cursor += 42

    bullets = chapter.get("on_screen_bullets") or []
    for b_idx, bullet in enumerate(bullets[:3]):
        is_active = b_idx == (active_bullet_idx % max(1, len(bullets)))
        card_fill = "#13223b" if is_active else "#0d1628"
        border_col = accent if is_active else "#1f2e4a"
        card_top = y_cursor
        card_bottom = card_top + 110
        d.rounded_rectangle((85, card_top, 1110, card_bottom), 14, fill=card_fill, outline=border_col, width=2)
        d.ellipse((112, card_top + 43, 134, card_top + 65), fill=accent if is_active else dim)
        b_lines = _wrap(str(bullet), 30, 920)
        for li, bl in enumerate(b_lines[:2]):
            d.text((156, card_top + 24 + li * 36), bl, font=_font(30, bold=is_active), fill="#f1f5f9" if is_active else dim)
        y_cursor = card_bottom + 20

    # Right radar/timeline panel frame
    d.rounded_rectangle((1160, 140, 1835, 795), 20, fill="#060c18", outline="#1e3150", width=2)
    d.text((1195, 172), f"PUBLIC SOURCE: {source_name}", font=_font(20), fill=dim, anchor="lt")

    # Bottom broadcast lower-third caption strip
    d.rounded_rectangle((80, 845, WIDTH - 80, 1005), 16, fill="#050914", outline="#1f2f4d", width=2)
    cap_lines = _wrap(caption, 38, WIDTH - 240)
    cap_y = 892 if len(cap_lines) > 1 else 920
    for li, cl in enumerate(cap_lines[:2]):
        d.text((WIDTH // 2, cap_y + li * 48), cl, font=_font(38), fill="#ffffff", anchor="mm")

    d.line((80, 1038, WIDTH - 80, 1038), fill="#1c2b45", width=8)
    return img


def _draw_dynamic_right_panel(
    d: ImageDraw.ImageDraw,
    genre: str,
    ch_idx: int,
    global_progress: float,
) -> None:
    _, accent, secondary, dim, _ = DOC_THEMES.get(genre, DOC_THEMES["geopolitics"])
    cx, cy = 1498, 478

    if genre == "history":
        for r_idx, radius in enumerate((215, 155, 95)):
            d.ellipse((cx - radius, cy - radius, cx + radius, cy + radius), outline="#3a2c1d", width=3)
            ang = global_progress * math.pi * (2.5 if r_idx % 2 == 0 else -2.5) + ch_idx
            d.line(
                (cx - radius * math.cos(ang), cy - radius * math.sin(ang), cx + radius * math.cos(ang), cy + radius * math.sin(ang)),
                fill=secondary if r_idx == 1 else accent,
                width=3,
            )
        for tick in range(12):
            a = tick * math.pi / 6
            tx, ty = cx + 215 * math.cos(a), cy + 215 * math.sin(a)
            d.ellipse((tx - 7, ty - 7, tx + 7, ty + 7), fill=accent if tick <= (ch_idx * 2) % 12 else dim)
        return

    # Geopolitics / Current Affairs strategic radar & linked nodes
    for radius in (225, 160, 95):
        d.ellipse((cx - radius, cy - radius, cx + radius, cy + radius), outline="#1a304d", width=2)
    d.line((cx - 245, cy, cx + 245, cy), fill="#162842", width=2)
    d.line((cx, cy - 245, cx, cy + 245), fill="#162842", width=2)

    sweep = global_progress * 6.28 * 4.0
    d.line((cx, cy, cx + 225 * math.cos(sweep), cy + 225 * math.sin(sweep)), fill=accent, width=4)

    nodes = [
        (cx + int(175 * math.cos(k * 1.05 + 0.3)), cy + int(145 * math.sin(k * 1.05 + 0.3)))
        for k in range(6)
    ]
    for idx_a, p1 in enumerate(nodes):
        for p2 in nodes[idx_a + 1 :]:
            d.line((p1, p2), fill="#173352", width=2)
    active = ch_idx % len(nodes)
    for k, (nx, ny) in enumerate(nodes):
        col = secondary if k == active else (accent if k == (active + 2) % len(nodes) else "#355375")
        r = 14 if k == active else 8
        d.ellipse((nx - r, ny - r, nx + r, ny + r), fill=col)
    d.ellipse((cx - 12, cy - 12, cx + 12, cy + 12), fill=accent)


def render_longform(package: dict[str, Any], output_path: Path, settings: Settings) -> Path:
    """Render a 16:9 1920x1080 chaptered documentary MP4 and populate chapter_timestamps."""
    ffmpeg = os.getenv("FFMPEG_BIN") or shutil.which("ffmpeg") or r"C:\Program Files (x86)\EaseUS\Fixo\ffmpeg.exe"
    chapters = package.get("chapters") or []
    if not chapters:
        raise ValueError("Long-form package has no chapters.")

    voice = settings.longform_voice or "en-GB-RyanNeural"
    genre = str(package.get("genre", "geopolitics")).lower()
    _, accent, _, _, _ = DOC_THEMES.get(genre, DOC_THEMES["geopolitics"])

    # Break each chapter into crisp 7-word lower-third beats while preserving chapter ownership
    beat_records: list[tuple[int, dict[str, Any], str, int]] = []
    for ch_idx, ch in enumerate(chapters):
        sentences = re.split(r"(?<=[.!?])\s+", str(ch["narration"]).strip())
        ch_beats: list[str] = []
        for sent in sentences:
            words = sent.split()
            ch_beats.extend(" ".join(words[i : i + 7]) for i in range(0, len(words), 7))
        if not ch_beats:
            ch_beats = [ch["chapter_title"]]
        total_ch_beats = len(ch_beats)
        for b_idx, beat_text in enumerate(ch_beats):
            bullet_idx = int((b_idx / max(1, total_ch_beats)) * len(ch.get("on_screen_bullets") or [1]))
            beat_records.append((ch_idx, ch, beat_text, bullet_idx))

    lines = [rec[2] for rec in beat_records]
    output = Path(output_path).resolve()
    output.parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(dir=output.parent) as temp:
        root = Path(temp)
        _synthesize_segments(lines, root, ffmpeg, voice=voice)

        counts: list[int] = []
        chapter_start_frames: dict[int, int] = {}
        running_frames = 0
        with wave.open(str(root / "voice.wav"), "wb") as dest:
            for i, (ch_idx, _ch, _line, _b_idx) in enumerate(beat_records):
                if ch_idx not in chapter_start_frames:
                    chapter_start_frames[ch_idx] = running_frames
                with wave.open(str(root / f"{i}.wav"), "rb") as src:
                    rate = src.getframerate()
                    if i == 0:
                        dest.setparams(src.getparams())
                    count = math.ceil(src.getnframes() * FPS / rate)
                    counts.append(count)
                    running_frames += count
                    padding = round(count * rate / FPS) - src.getnframes()
                    raw = src.readframes(src.getnframes())
                    if padding > 0:
                        raw += bytes(padding * src.getsampwidth() * src.getnchannels())
                    elif padding < 0:
                        trim_bytes = abs(padding) * src.getsampwidth() * src.getnchannels()
                        raw = raw[:-trim_bytes] if trim_bytes < len(raw) else raw
                    dest.writeframes(raw)

        # Populate exact clickable YouTube chapter timestamps
        timestamps = [
            f"{_fmt_chapter_ts(chapter_start_frames.get(idx, 0) / FPS)} {ch['chapter_title']}"
            for idx, ch in enumerate(chapters)
        ]
        package["chapter_timestamps"] = timestamps

        total_frames = max(1, sum(counts))
        audio_filter = (
            "aevalsrc='0.35*sin(2*PI*98*t)+0.25*sin(2*PI*146.83*t)+0.15*sin(2*PI*196*t)':s=48000:c=mono,"
            "lowpass=f=320,volume=0.04[bgm];"
            "[1:a]aresample=48000[voice];"
            "[voice][bgm]amix=inputs=2:duration=first:normalize=0,"
            "loudnorm=I=-15:TP=-1.5:LRA=11[aout]"
        )

        cmd = [
            ffmpeg,
            "-loglevel",
            "error",
            "-f",
            "image2pipe",
            "-framerate",
            str(FPS),
            "-vcodec",
            "png",
            "-i",
            "-",
            "-i",
            "voice.wav",
            "-filter_complex",
            audio_filter,
            "-map",
            "0:v",
            "-map",
            "[aout]",
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "20",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            "-ar",
            "48000",
            "-shortest",
            "-movflags",
            "+faststart",
            "longform.mp4",
        ]

        with subprocess.Popen(cmd, stdin=subprocess.PIPE, cwd=root) as proc:
            frame = 0
            for (ch_idx, ch, beat_text, bullet_idx), count in zip(beat_records, counts):
                base = _draw_static_chapter_base(package, ch, len(chapters), beat_text, bullet_idx)
                for _j in range(count):
                    image = base.copy()
                    d = ImageDraw.Draw(image)
                    _draw_dynamic_right_panel(d, genre, ch_idx, frame / total_frames)
                    frame += 1
                    d.line((80, 1038, 80 + (WIDTH - 160) * frame / total_frames, 1038), fill=accent, width=8)
                    buf = io.BytesIO()
                    image.save(buf, format="PNG", compress_level=1)
                    proc.stdin.write(buf.getbuffer())
            proc.stdin.close()
            if proc.wait():
                raise RuntimeError("FFmpeg long-form render failed")
        (root / "longform.mp4").replace(output)
    return output
