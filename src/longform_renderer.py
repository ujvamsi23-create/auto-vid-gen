"""16:9 (1920x1080) horizontal documentary renderer with gapless neural TTS and dynamic visuals."""

from __future__ import annotations

import math
import os
import shutil
import subprocess
import tempfile
import wave
from functools import lru_cache
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont

from src.config import Settings
from src.media_utils import (
    TimedBeat,
    blend_crossfade,
    create_gradient_backdrop,
    draw_audio_visualizer,
    draw_karaoke_caption,
    fetch_public_visuals,
    ken_burns_crop,
    synthesize_continuous_speech,
)
from src.music_gen import prepare_background_music


FPS = 30
WIDTH = 1920
HEIGHT = 1080

DOC_THEMES = {
    "geopolitics": ("#080f1d", "#38bdf8", "#f59e0b", "#94a3b8", "GEOPOLITICS"),
    "current_affairs": ("#0b111e", "#2dd4bf", "#fb7185", "#94a3b8", "WORLD AFFAIRS"),
    "history": ("#130f0c", "#fbbf24", "#ea580c", "#b8a898", "WORLD HISTORY"),
}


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


def _draw_static_chapter_base(
    package: dict[str, Any],
    chapter: dict[str, Any],
    total_chapters: int,
    caption: str,
    active_bullet_idx: int,
    draw_caption: bool = True,
    backdrop: Image.Image | None = None,
) -> Image.Image:
    genre = str(package.get("genre", "geopolitics")).lower()
    bg, accent, secondary, dim, genre_label = DOC_THEMES.get(genre, DOC_THEMES["geopolitics"])
    brand = os.getenv("CHANNEL_NAME", "Parallax Pulse").strip().upper()
    ch_num = int(chapter["chapter_number"])
    region = str(chapter.get("region_label") or package.get("region_hint") or "GLOBAL").upper()
    source_name = str(package.get("source_name") or "PUBLIC DATA").upper()

    img = backdrop.copy() if backdrop is not None else create_gradient_backdrop(WIDTH, HEIGHT, bg, accent, secondary)
    d = ImageDraw.Draw(img)

    # Subtle editorial map grid
    for gx in range(80, WIDTH, 120):
        d.line((gx, 95, gx, 830), fill="#121d33", width=1)
    for gy in range(110, 830, 120):
        d.line((80, gy, WIDTH - 80, gy), fill="#121d33", width=1)

    # Top broadcast header bar
    d.rectangle((0, 0, WIDTH, 86), fill="#050914")
    d.rounded_rectangle((72, 20, 440, 66), 16, fill="#0c172b", outline="#1d3557", width=2)
    d.text((92, 43), f"{brand}   |   {genre_label}", font=_font(24), fill=accent, anchor="lm")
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
        card_fill = "#132442" if is_active else "#0c1526"
        border_col = accent if is_active else "#1e2e4a"
        card_top = y_cursor
        card_bottom = card_top + 110
        d.rounded_rectangle((85, card_top, 1110, card_bottom), 14, fill=card_fill, outline=border_col, width=2)
        d.ellipse((112, card_top + 43, 134, card_top + 65), fill=accent if is_active else dim)
        b_lines = _wrap(str(bullet), 30, 920)
        for li, bl in enumerate(b_lines[:2]):
            d.text((156, card_top + 24 + li * 36), bl, font=_font(30, bold=is_active), fill="#f1f5f9" if is_active else dim)
        y_cursor = card_bottom + 20

    # Right visual stage frame (hosts changing Ken Burns photos + dynamic overlays)
    d.rounded_rectangle((1160, 140, 1835, 795), 22, fill="#060c18", outline="#233a5e", width=2)
    d.text((1195, 168), f"PUBLIC SOURCE: {source_name}", font=_font(19), fill=dim, anchor="lt")

    # Bottom broadcast lower-third caption strip
    d.rounded_rectangle((80, 845, WIDTH - 80, 1005), 18, fill="#060b16", outline="#223656", width=2)
    if draw_caption and caption:
        cap_lines = _wrap(caption, 38, WIDTH - 240)
        cap_y = 892 if len(cap_lines) > 1 else 920
        for li, cl in enumerate(cap_lines[:2]):
            d.text((WIDTH // 2, cap_y + li * 48), cl, font=_font(38), fill="#ffffff", anchor="mm")

    d.line((80, 1038, WIDTH - 80, 1038), fill="#1c2b45", width=8)
    return img


def _draw_dynamic_right_panel(
    d: ImageDraw.ImageDraw,
    genre: str,
    beat_idx: int,
    global_progress: float,
) -> None:
    _, accent, secondary, dim, _ = DOC_THEMES.get(genre, DOC_THEMES["geopolitics"])
    cx, cy = 1498, 495
    mode = (beat_idx // 2) % 3

    if genre == "history" or mode == 1:
        for r_idx, radius in enumerate((215, 155, 95)):
            d.ellipse((cx - radius, cy - radius, cx + radius, cy + radius), outline="#3a2c1d", width=3)
            ang = global_progress * math.pi * (3.0 if r_idx % 2 == 0 else -3.0) + beat_idx
            d.line(
                (cx - radius * math.cos(ang), cy - radius * math.sin(ang), cx + radius * math.cos(ang), cy + radius * math.sin(ang)),
                fill=secondary if r_idx == 1 else accent,
                width=3,
            )
        for tick in range(12):
            a = tick * math.pi / 6
            tx, ty = cx + 215 * math.cos(a), cy + 215 * math.sin(a)
            d.ellipse((tx - 7, ty - 7, tx + 7, ty + 7), fill=accent if tick <= (beat_idx % 12) else dim)
        return

    if mode == 2:
        # Telemetry wave + comparative bar metrics
        for bar_i in range(7):
            bx = 1230 + bar_i * 78
            bh = int(90 + 180 * abs(math.sin(global_progress * 8 + bar_i * 0.7)))
            d.rounded_rectangle((bx, 690 - bh, bx + 48, 690), 8, fill=accent if bar_i == beat_idx % 7 else "#1f3a5f")
        return

    # Strategic radar & linked geopolitical nodes
    for radius in (225, 160, 95):
        d.ellipse((cx - radius, cy - radius, cx + radius, cy + radius), outline="#1a304d", width=2)
    d.line((cx - 245, cy, cx + 245, cy), fill="#162842", width=2)
    d.line((cx, cy - 245, cx, cy + 245), fill="#162842", width=2)

    sweep = global_progress * 6.28 * 4.5
    d.line((cx, cy, cx + 225 * math.cos(sweep), cy + 225 * math.sin(sweep)), fill=accent, width=4)

    nodes = [
        (cx + int(175 * math.cos(k * 1.05 + 0.3)), cy + int(145 * math.sin(k * 1.05 + 0.3)))
        for k in range(6)
    ]
    for idx_a, p1 in enumerate(nodes):
        for p2 in nodes[idx_a + 1 :]:
            d.line((p1, p2), fill="#173352", width=2)
    active = beat_idx % len(nodes)
    for k, (nx, ny) in enumerate(nodes):
        col = secondary if k == active else (accent if k == (active + 2) % len(nodes) else "#355375")
        r = 14 if k == active else 8
        d.ellipse((nx - r, ny - r, nx + r, ny + r), fill=col)
    d.ellipse((cx - 12, cy - 12, cx + 12, cy + 12), fill=accent)


def render_longform(package: dict[str, Any], output_path: Path, settings: Settings) -> Path:
    """Render a 16:9 documentary with gapless continuous chapter speech, Ken Burns photos, and timestamps."""
    ffmpeg = os.getenv("FFMPEG_BIN") or shutil.which("ffmpeg") or r"C:\Program Files (x86)\EaseUS\Fixo\ffmpeg.exe"
    chapters = package.get("chapters") or []
    if not chapters:
        raise ValueError("Long-form package has no chapters.")

    voice = settings.longform_voice or "en-GB-RyanNeural"
    genre = str(package.get("genre", "geopolitics")).lower()
    bg, accent, secondary, dim, _ = DOC_THEMES.get(genre, DOC_THEMES["geopolitics"])

    output = Path(output_path).resolve()
    output.parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(dir=output.parent) as temp:
        root = Path(temp)

        # Fetch public Wikimedia visuals for the documentary and its chapters
        queries = [str(package.get("topic", "")), str(package.get("title", ""))]
        queries.extend(str(ch.get("chapter_title", "")) for ch in chapters[:4])
        img_paths = fetch_public_visuals(queries, root / "media", target_width=645, target_height=565, max_images=8)
        stage_images: list[Image.Image] = []
        for p in img_paths:
            with Image.open(p) as im:
                stage_images.append(im.copy())

        # Synthesize ONE continuous gapless WAV per chapter so every full sentence flows naturally
        all_beats: list[tuple[int, dict[str, Any], TimedBeat, int, float]] = []
        chapter_wavs: list[Path] = []
        chapter_start_frames: dict[int, int] = {}
        running_frames = 0
        running_sec = 0.0

        for ch_idx, ch in enumerate(chapters):
            ch_dir = root / f"ch_{ch_idx:02d}"
            ch_dir.mkdir(parents=True, exist_ok=True)
            ch_wav, ch_beats, ch_dur = synthesize_continuous_speech(
                full_text=str(ch["narration"]).strip(),
                root=ch_dir,
                ffmpeg=ffmpeg,
                voice=voice,
                rate="+2%",
                fps=FPS,
                words_per_beat=7,
                out_wav_name="chapter.wav",
            )
            chapter_wavs.append(ch_wav)
            chapter_start_frames[ch_idx] = running_frames
            num_bullets = max(1, len(ch.get("on_screen_bullets") or []))
            for b_idx, beat in enumerate(ch_beats):
                bullet_idx = int((b_idx / max(1, len(ch_beats))) * num_bullets)
                all_beats.append((ch_idx, ch, beat, bullet_idx, running_sec))
                running_frames += beat.frame_count
            running_sec += ch_dur

        # Concatenate continuous chapter WAVs seamlessly
        combined_wav = root / "voice.wav"
        with wave.open(str(combined_wav), "wb") as dest:
            for idx_w, cw in enumerate(chapter_wavs):
                with wave.open(str(cw), "rb") as src:
                    if idx_w == 0:
                        dest.setparams(src.getparams())
                    dest.writeframes(src.readframes(src.getnframes()))

        package["chapter_timestamps"] = [
            f"{_fmt_chapter_ts(chapter_start_frames.get(idx, 0) / FPS)} {ch['chapter_title']}"
            for idx, ch in enumerate(chapters)
        ]

        total_frames = max(1, running_frames)
        bgm_wav = prepare_background_music(
            duration_sec=max(total_frames / float(FPS) + 1.0, 2.0),
            genre=genre,
            root=root,
            ffmpeg=ffmpeg,
            base_dir=Path(__file__).resolve().parent.parent,
        )
        backdrop = create_gradient_backdrop(WIDTH, HEIGHT, bg, accent, secondary)
        audio_filter = (
            "[1:a]aresample=48000,highpass=f=80,acompressor=threshold=-20dB:ratio=2.5:attack=15:release=180[voice];"
            "[2:a]aresample=48000,volume=0.05[bgm];"
            "[voice][bgm]amix=inputs=2:duration=first:normalize=0,"
            "loudnorm=I=-15:TP=-1.5:LRA=11[aout]"
        )

        cmd = [
            ffmpeg,
            "-loglevel",
            "error",
            "-f",
            "rawvideo",
            "-vcodec",
            "rawvideo",
            "-pix_fmt",
            "rgb24",
            "-s",
            f"{WIDTH}x{HEIGHT}",
            "-framerate",
            str(FPS),
            "-i",
            "-",
            "-i",
            str(combined_wav),
            "-i",
            str(bgm_wav),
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
            last_slot_img: Image.Image | None = None
            last_photo_slot = -1
            for global_beat_idx, (ch_idx, ch, beat, bullet_idx, ch_offset_sec) in enumerate(all_beats):
                base = _draw_static_chapter_base(
                    package,
                    ch,
                    len(chapters),
                    beat.text,
                    bullet_idx,
                    draw_caption=False,
                    backdrop=backdrop,
                )
                photo_slot = global_beat_idx // 3
                use_photo = bool(stage_images) and (photo_slot % 3 != 2)
                active_img = stage_images[photo_slot % len(stage_images)] if use_photo else None
                if active_img is not None and photo_slot != last_photo_slot and last_photo_slot >= 0 and last_slot_img is not None:
                    prev_for_fade = last_slot_img
                else:
                    prev_for_fade = None

                slot_frame = 0
                for j in range(beat.frame_count):
                    image = base.copy()
                    d = ImageDraw.Draw(image)
                    t_sec = frame / float(FPS)
                    beat_t_sec = max(0.0, t_sec - ch_offset_sec)
                    local_progress = j / max(1, beat.frame_count)
                    if active_img is not None:
                        kb = ken_burns_crop(active_img, 645, 565, progress=local_progress, variant=photo_slot)
                        blended = blend_crossfade(prev_for_fade, kb, frame_in_slot=slot_frame, transition_frames=8)
                        image.paste(blended, (1175, 205))
                        d.rounded_rectangle((1175, 205, 1820, 770), 12, outline=accent, width=2)
                        last_slot_img = blended
                        last_photo_slot = photo_slot
                    else:
                        _draw_dynamic_right_panel(d, genre, global_beat_idx, frame / total_frames)

                    draw_audio_visualizer(
                        d,
                        x0=1610,
                        y_mid=176,
                        width=205,
                        bar_count=18,
                        t_sec=t_sec,
                        accent_hex=accent,
                        secondary_hex=secondary,
                        max_half_height=11,
                    )
                    draw_karaoke_caption(
                        d,
                        beat=beat,
                        t_sec=beat_t_sec,
                        box_x=130,
                        box_y=874,
                        max_width=WIDTH - 260,
                        max_lines=2,
                        start_size=38,
                        min_size=26,
                        line_spacing=1.24,
                        font_fn=_font,
                        active_hex=accent,
                        spoken_hex="#ffffff",
                        upcoming_hex=dim,
                        center=True,
                    )
                    frame += 1
                    slot_frame += 1
                    d.line((80, 1038, 80 + (WIDTH - 160) * frame / total_frames, 1038), fill=accent, width=8)
                    proc.stdin.write(image.tobytes())
            proc.stdin.close()
            if proc.wait():
                raise RuntimeError("FFmpeg long-form render failed")
        (root / "longform.mp4").replace(output)
    return output
