"""16:9 (1920x1080) horizontal documentary renderer with gapless neural TTS and dynamic visuals."""

from __future__ import annotations

import errno
import logging
import math
import os
import shutil
import subprocess
import tempfile
import wave
from collections.abc import Callable, Iterator
from dataclasses import replace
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
from src.music_gen import build_voice_bgm_filter, prepare_background_music
from src.process_utils import hidden_subprocess_kwargs
from src.render_guardrails import (
    audit_rendered_video,
    validate_pre_render_package,
)
from src.studio_gl import (
    CAMERA_MOTIONS,
    SCENE_ARCHETYPES,
    build_minimal_overlay,
    compute_speech_pulse,
    default_scene_for_genre,
    render_studio_frames,
)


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


def _align_chapter(beats: list[TimedBeat], offset: float, duration: float, frame: int) -> list[TimedBeat]:
    """Round on the combined audio timeline, not once per chapter."""
    end = math.ceil((offset + duration) * FPS)
    if not beats or end - frame < len(beats):
        raise ValueError("Chapter has insufficient audio for its caption beats")
    aligned = []
    for i, beat in enumerate(beats):
        remaining = len(beats) - i - 1
        target = round((offset + beat.end_sec) * FPS) if remaining else end
        stop = min(end - remaining, max(frame + 1, target))
        aligned.append(replace(beat, frame_count=stop - frame))
        frame = stop
    return aligned


def _write_frame(pipe, pixels: bytes) -> None:
    """Unbuffered Windows pipes may accept only part of a 6 MB RGB frame."""
    data = memoryview(pixels)
    while data:
        written = pipe.write(data[:1024 * 1024])
        if not written:
            raise BrokenPipeError(errno.EPIPE, "Video pipe closed")
        data = data[written:]


def _encode_video(cmd: list[str], root: Path, frames: Callable[[], Iterator[bytes]], total: int) -> Path:
    """Retry only the video pass on a lost pipe or encoder memory failure."""
    failures = []
    for attempt in range(2):
        target = root / f"longform-{attempt}.mp4"
        # Reduce x264's frame buffering if the first process exited under load.
        options = ["-threads", "2", "-tune", "zerolatency"] if attempt else ["-threads", "6"]
        pipe_error = None
        sent = 0
        with tempfile.TemporaryFile(dir=root) as errors, subprocess.Popen(
            [*cmd, *options, target.name], stdin=subprocess.PIPE, cwd=root, stderr=errors, bufsize=0,
            **hidden_subprocess_kwargs(),
        ) as proc:
            for pixels in frames():
                try:
                    _write_frame(proc.stdin, pixels)
                except OSError as exc:
                    pipe_error = exc
                    break
                sent += 1
            proc.stdin.close()
            code = proc.wait()
            errors.seek(max(0, errors.tell() - 4096))
            detail = errors.read().decode(errors="replace").strip()
        if pipe_error is None and code == 0 and sent == total and target.is_file() and target.stat().st_size:
            return target
        failures.append(f"FFmpeg video pass {attempt + 1} stopped after {sent}/{total} frames "
                        f"(exit {code}): {detail or pipe_error or 'incomplete output'}")
        memory_error = any(msg in detail.lower() for msg in ("out of memory", "cannot allocate memory", "malloc failed"))
        lost_pipe = pipe_error is not None and pipe_error.errno in (errno.EINVAL, errno.EPIPE)
        if attempt or not (memory_error or (lost_pipe and not detail)):
            raise RuntimeError("\n".join(failures)) from pipe_error
        logging.getLogger("auto_vid_gen").warning("%s. Retrying video with smaller buffers.", failures[-1])
        target.unlink(missing_ok=True)


def render_longform(package: dict[str, Any], output_path: Path, settings: Settings, *,
                    sequence=None, speech=None) -> Path:
    """Render a 16:9 documentary with gapless continuous chapter speech, Ken Burns photos, and timestamps."""
    ffmpeg = os.getenv("FFMPEG_BIN") or shutil.which("ffmpeg") or r"C:\Program Files (x86)\EaseUS\Fixo\ffmpeg.exe"
    chapters = package.get("chapters") or []
    if not chapters:
        raise ValueError("Long-form package has no chapters.")
    validate_pre_render_package(package, WIDTH, HEIGHT)
    chapters = package.get("chapters") or []

    cinematic = os.getenv("LONGFORM_CINEMA", "1") != "0"
    voice = "en-US-AvaMultilingualNeural" if package.get("series") == "orbital-stories" else settings.longform_voice or "en-GB-RyanNeural"
    if cinematic:
        voice = os.getenv("CINEMA_VOICE") or voice
    genre = str(package.get("genre", "geopolitics")).lower()
    bg, accent, secondary, dim, _ = DOC_THEMES.get(genre, DOC_THEMES["geopolitics"])

    output = Path(output_path).resolve()
    output.parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(dir=output.parent) as temp:
        root = Path(temp)

        # Fetch public Wikimedia visuals for the documentary and its chapters
        queries = [str(package.get("topic", "")), str(package.get("title", ""))]
        queries.extend(str(ch.get("chapter_title", "")) for ch in chapters[:4])
        img_paths = [] if cinematic else fetch_public_visuals(queries, root / "media", target_width=1920, target_height=1080, max_images=10)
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
            ch_wav, ch_beats, ch_dur = (speech or synthesize_continuous_speech)(
                full_text=str(ch["narration"]).strip(),
                root=ch_dir,
                ffmpeg=ffmpeg,
                voice=voice,
                rate="-4%",
                fps=FPS,
                words_per_beat=5,
                out_wav_name="chapter.wav",
            )
            chapter_wavs.append(ch_wav)
            chapter_start_frames[ch_idx] = running_frames
            ch_beats = _align_chapter(ch_beats, running_sec, ch_dur, running_frames)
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
            duration_sec=max(total_frames / float(FPS), 2.0),
            genre=genre,
            root=root,
            ffmpeg=ffmpeg,
            base_dir=Path(__file__).resolve().parent.parent,
        )
        backdrop = create_gradient_backdrop(WIDTH, HEIGHT, bg, accent, secondary)
        audio_filter = build_voice_bgm_filter(voice_input_idx=0, bgm_input_idx=1, bgm_volume=0.145)

        # Finish the mix before opening the video pipe. The voice determines the
        # mix duration and the timed beats determine the exact video duration.
        audio_path = root / "mix.m4a"
        mix = subprocess.run(
            [ffmpeg, "-nostdin", "-loglevel", "error", "-i", str(combined_wav), "-i", str(bgm_wav),
             "-filter_complex", audio_filter,
             "-map", "[aout]", "-c:a", "aac", "-b:a", "192k", "-ar", "48000", str(audio_path)],
            capture_output=True,
            **hidden_subprocess_kwargs(),
        )
        if mix.returncode:
            raise RuntimeError("FFmpeg audio mix failed: " + mix.stderr.decode(errors="replace")[-1500:])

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
            str(audio_path),
            "-map",
            "0:v",
            "-map",
            "1:a",
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "17",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "copy",
            "-movflags",
            "+faststart",
        ]

        def frames() -> Iterator[bytes]:
            slot_total_frames: dict[int, int] = {}
            for gb_idx, (_, _, bt, _, _) in enumerate(all_beats):
                sl = gb_idx // 3
                slot_total_frames[sl] = slot_total_frames.get(sl, 0) + bt.frame_count

            frame = 0
            last_slot_img: Image.Image | None = None
            last_photo_slot = -1
            slot_cursor: dict[int, int] = {}
            for global_beat_idx, (ch_idx, ch, beat, bullet_idx, ch_offset_sec) in enumerate(all_beats):
                photo_slot = global_beat_idx // 3
                use_photo = bool(stage_images)
                active_img = stage_images[photo_slot % len(stage_images)] if use_photo else None
                prev_for_fade = (
                    last_slot_img
                    if (active_img is not None and photo_slot != last_photo_slot and last_photo_slot >= 0 and last_slot_img is not None)
                    else None
                )
                base = None if active_img is not None else _draw_static_chapter_base(
                    package,
                    ch,
                    len(chapters),
                    beat.text,
                    bullet_idx,
                    draw_caption=False,
                    backdrop=backdrop,
                )

                for j in range(beat.frame_count):
                    t_sec = frame / float(FPS)
                    beat_t_sec = max(0.0, t_sec - ch_offset_sec)
                    cur_slot_f = slot_cursor.get(photo_slot, 0)
                    slot_dur_f = max(1, slot_total_frames.get(photo_slot, beat.frame_count))
                    continuous_progress = cur_slot_f / float(slot_dur_f)

                    if active_img is not None:
                        kb = ken_burns_crop(active_img, WIDTH, HEIGHT, progress=continuous_progress, variant=photo_slot)
                        bg_frame = blend_crossfade(prev_for_fade, kb, frame_in_slot=cur_slot_f, transition_frames=10).copy()
                        last_slot_img = bg_frame.copy()
                        last_photo_slot = photo_slot
                        ch_label = f"{str(package.get('genre', 'GEOPOLITICS')).upper()} · CH {int(ch['chapter_number']):02d}/{len(chapters):02d} — {ch['chapter_title'][:48]}"
                        ov = build_minimal_overlay(
                            width=WIDTH,
                            height=HEIGHT,
                            title=str(ch.get("chapter_title", "")) if frame == 0 else "",
                            beat=beat,
                            t_sec=beat_t_sec,
                            frame_idx=frame,
                            fps=FPS,
                            accent_hex=accent,
                            chapter_label=ch_label,
                            show_subscribe_cta=(frame >= max(int(FPS * 3.0), total_frames - int(FPS * 6.0))),
                        )
                        image = Image.alpha_composite(bg_frame.convert("RGBA"), ov).convert("RGB")
                    else:
                        image = base.copy()
                        d = ImageDraw.Draw(image)
                        _draw_dynamic_right_panel(d, genre, global_beat_idx, frame / total_frames)
                        draw_karaoke_caption(
                            d,
                            beat=beat,
                            t_sec=beat_t_sec,
                            box_x=130,
                            box_y=874,
                            max_width=WIDTH - 260,
                            max_lines=2,
                            start_size=36,
                            min_size=24,
                            line_spacing=1.20,
                            font_fn=_font,
                            active_hex=accent,
                            spoken_hex="#ffffff",
                            upcoming_hex=dim,
                            center=True,
                        )
                        d.line((80, 1054, 80 + (WIDTH - 160) * (frame + 1) / total_frames, 1054), fill=accent, width=6)
                    frame += 1
                    slot_cursor[photo_slot] = cur_slot_f + 1
                    yield image.tobytes()

        if cinematic:
            from src.documentary import chapter_photos, photo_frames, with_captions
            if sequence is None and (all(ch.get("subject") for ch in chapters) or package.get("clip_query")):
                sequence = chapter_photos(package, root)
            if sequence:
                def photography():
                    yield from photo_frames(package, sequence, chapter_start_frames, total_frames, all_beats, FPS)
                _encode_video(cmd, root, photography, total_frames).replace(output)
                audit_rendered_video(output, WIDTH, HEIGHT, ffmpeg, min_duration_sec=running_sec - 0.5)
                return output

        if cinematic:
            try:
                from src.cinema import frames as cinema_frames
                def film():
                    frames = cinema_frames(package, chapter_start_frames, total_frames, root, WIDTH, HEIGHT, FPS)
                    yield from with_captions(frames, package, all_beats, chapter_start_frames, FPS)
                _encode_video(cmd, root, film, total_frames).replace(output)
                audit_rendered_video(output, WIDTH, HEIGHT, ffmpeg, min_duration_sec=running_sec - 0.5)
                return output
            except Exception:
                logging.getLogger("auto_vid_gen").exception("Cinema unavailable, retaining audio for standard render")
                for attempt in range(2):
                    (root / f"longform-{attempt}.mp4").unlink(missing_ok=True)
        if not stage_images:
            package["visual_review"] = "No matched documentary pictures available"
        if not stage_images and os.getenv("ENABLE_STUDIO_GL", "true").strip().lower() not in {"0", "false", "no", "off"}:
            try:
                gl_beats = [replace(bt, start_sec=ch_off + bt.start_sec, end_sec=ch_off + bt.end_sec) for _, _, bt, _, ch_off in all_beats]
                scene_name = str(package.get("visual_scene") or "").strip().lower()
                if scene_name not in SCENE_ARCHETYPES:
                    scene_name = default_scene_for_genre(genre)
                cam_motion = str(package.get("camera_motion") or "flyover").strip().lower()
                if cam_motion not in CAMERA_MOTIONS:
                    cam_motion = "flyover"
                pulse = compute_speech_pulse(combined_wav, FPS, total_frames)
                cand_iter = render_studio_frames(
                    width=WIDTH,
                    height=HEIGHT,
                    fps=FPS,
                    beats=gl_beats,
                    title=str(package.get("title", "")),
                    scene_name=scene_name,
                    camera_motion=cam_motion,
                    accent_hex=accent,
                    secondary_hex=secondary,
                    speech_pulse=pulse,
                )
                first_gl = next(cand_iter, None)
                if first_gl is not None:
                    def gl_film():
                        yield first_gl
                        yield from cand_iter
                    _encode_video(cmd, root, gl_film, total_frames).replace(output)
                    audit_rendered_video(output, WIDTH, HEIGHT, ffmpeg, min_duration_sec=running_sec - 0.5)
                    return output
            except Exception:
                logging.getLogger("auto_vid_gen").exception("Studio GL unavailable for longform, using standard frames")
                for attempt in range(2):
                    (root / f"longform-{attempt}.mp4").unlink(missing_ok=True)
        _encode_video(cmd, root, frames, total_frames).replace(output)
    audit_rendered_video(output, WIDTH, HEIGHT, ffmpeg, min_duration_sec=running_sec - 0.5)
    return output
