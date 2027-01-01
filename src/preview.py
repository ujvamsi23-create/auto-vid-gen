"""Windows vertical video renderer with gapless continuous neural TTS, ambient bed, and changing visuals."""
import json
import logging
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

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
    pick_scene_for_story,
    render_studio_frames,
)


LINES = [
    "Can you find thirteen in four guesses?",
    "The numbers are sorted. Start in the middle.",
    "Eight is too low. Drop everything up to eight.",
    "Twelve is still too low. Keep the last three.",
    "Fourteen is too high. Only one number survives.",
    "Thirteen. Four guesses, instead of counting through thirteen numbers.",
    "That's binary search. Every miss cuts the search space at least in half.",
]
SAMPLE = {"title": "Find 13 in\nfour guesses", "narration": " ".join(LINES), "genre": "future-tech"}
FPS = 30
WHITE, MINT, DIM, BG = "#f6f3eb", "#5bffcb", "#9aafbf", "#081622"

THEMES = {
    "sci-fi": ("#070c1a", "#38bdf8", "#f59e0b", "#8ea4c8", "SCI-FI"),
    "mystery": ("#0d0814", "#fb7185", "#a78bfa", "#a092b8", "MYSTERY"),
    "history": ("#14100d", "#fbbf24", "#d97706", "#b8a898", "HISTORY"),
    "cosmos": ("#050b16", "#34d399", "#818cf8", "#8fa8bd", "COSMOS"),
    "future-tech": ("#081622", "#5bffcb", "#38bdf8", "#9aafbf", "FUTURE TECH"),
    "psychology": ("#140b18", "#f472b6", "#fb923c", "#b59eb8", "PSYCHOLOGY"),
    "explainer": ("#081622", "#5bffcb", "#38bdf8", "#9aafbf", "EXPLAINED"),
}

VOICE_BY_GENRE = {
    "sci-fi": ("en-US-AvaMultilingualNeural", "-4%"),
    "mystery": ("en-US-BrianMultilingualNeural", "-4%"),
    "history": ("en-GB-RyanNeural", "-4%"),
    "cosmos": ("en-US-AvaMultilingualNeural", "-4%"),
    "future-tech": ("en-US-EmmaMultilingualNeural", "-3%"),
    "psychology": ("en-US-ChristopherNeural", "-4%"),
    "explainer": ("en-US-AvaMultilingualNeural", "-4%"),
}


def _theme_for_story(story: dict) -> tuple[str, str, str, str, str]:
    genre = str(story.get("genre", "explainer")).strip().lower()
    return THEMES.get(genre, THEMES["explainer"])


def _voice_for_genre(genre: str) -> tuple[str, str]:
    override = os.getenv("EDGE_VOICE", "auto").strip()
    if override and override.lower() != "auto":
        return override, "-3%"
    return VOICE_BY_GENRE.get(genre.strip().lower(), VOICE_BY_GENRE["explainer"])


@lru_cache(None)
def font(size, bold=True):
    name = "segoeuib.ttf" if bold else "segoeui.ttf"
    return ImageFont.truetype(str(Path(os.environ["WINDIR"]) / "Fonts" / name), size)


def wrap(text, size, width=860):
    lines = []
    for paragraph in text.splitlines():
        line = ""
        for word in paragraph.split():
            candidate = f"{line} {word}".strip()
            if line and font(size).getlength(candidate) > width:
                lines.append(line)
                line = word
            else:
                line = candidate
        lines.append(line)
    return lines


def card(title, caption, idx, total, example, story=None, draw_caption=True, backdrop=None):
    bg, accent, secondary, dim, genre_label = _theme_for_story(story or {})
    brand = os.getenv("CHANNEL_NAME", "Parallax Pulse").strip().upper()
    badge = f"{brand}   /   COMPUTING" if example else f"{brand}   /   {genre_label}"
    image = backdrop.copy() if backdrop is not None else create_gradient_backdrop(1080, 1920, bg, accent, secondary)
    d = ImageDraw.Draw(image)
    d.rounded_rectangle((84, 146, 760, 202), 26, fill="#0b1526", outline="#223654", width=2)
    d.text((112, 174), badge, font=font(27), fill=accent, anchor="lm")
    d.text((972, 174), f"{idx+1:02} / {total:02}", font=font(30), fill=dim, anchor="rm")
    rows = [title]
    for size in range(118, 35, -4):
        rows = wrap(title, size, 890)
        if len(rows) * size * 1.2 <= 385 and all(font(size).getlength(r) <= 900 for r in rows):
            break
    for i, row in enumerate(rows):
        d.text((88, 282 + i * size * 1.15), row, font=font(size), fill=WHITE, anchor="lt")
    if example:
        for y in range(730, 1200, 36):
            for x in range(90, 975, 36):
                d.ellipse((x, y, x + 3, y + 3), fill="#234050")
    else:
        # Clean glassmorphic framed stage for dynamic Ken Burns images & multi-mode overlays
        d.rounded_rectangle((82, 650, 998, 1230), 26, fill="#050b16", outline="#284266", width=3)

    # Glassmorphic caption card behind karaoke subtitles
    d.rounded_rectangle((72, 1272, 1008, 1602), 24, fill="#07101f", outline="#1e324f", width=2)
    if draw_caption and caption:
        size = 60
        while size > 26 and (
            len(wrap(caption, size, 850)) > 4
            or any(font(size).getlength(row) > 850 for row in wrap(caption, size, 850))
        ):
            size -= 2
        for i, row in enumerate(wrap(caption, size, 850)):
            d.text((104, 1304 + i * size * 1.22), row, font=font(size), fill=WHITE, anchor="lt")
    d.line((90, 1648, 990, 1648), fill="#263b54", width=8)
    return image


def animate(d, idx, t, example, story=None, global_progress=0.0):
    if not example:
        bg, accent, secondary, dim, _ = _theme_for_story(story or {})
        cx, cy = 540, 940
        # Rotate visual motif every scene/beat so the screen constantly shifts even without photos
        scene_mode = (idx // 2) % 5

        if scene_mode == 0:
            # Starfield + rotating orbital telemetry rings
            for k in range(28):
                sx = 120 + ((k * 137 + idx * 19) % 840)
                sy = 690 + ((k * 97 + idx * 13) % 500)
                r = 2 + ((k + idx) % 3)
                d.ellipse((sx - r, sy - r, sx + r, sy + r), fill=dim if k % 2 else accent)
            for ring_idx, radius in enumerate((195, 135, 72)):
                d.ellipse((cx - radius, cy - radius, cx + radius, cy + radius), outline="#26405c", width=3)
                ang = (global_progress * 6.28 * (1.2 + ring_idx * 0.5)) + ring_idx
                px = cx + radius * math.cos(ang)
                py = cy + radius * math.sin(ang)
                col = accent if ring_idx % 2 == 0 else secondary
                d.ellipse((px - 10, py - 10, px + 10, py + 10), fill=col)
            d.ellipse((cx - 18, cy - 18, cx + 18, cy + 18), fill=accent)
            return

        if scene_mode == 1:
            # Sweeping radar & pulsing anomaly beacons
            for radius in (210, 150, 90):
                d.ellipse((cx - radius, cy - radius, cx + radius, cy + radius), outline="#283552", width=3)
            sweep = global_progress * 6.28 * 4.0
            d.line((cx, cy, cx + 210 * math.cos(sweep), cy + 210 * math.sin(sweep)), fill=accent, width=5)
            pulse = 18 + int(24 * abs(math.sin(t * math.pi * 2)))
            d.ellipse((cx - pulse, cy - pulse, cx + pulse, cy + pulse), outline=secondary, width=4)
            for k in range(6):
                a = k * math.pi / 3 + 0.4
                bx = cx + 150 * math.cos(a)
                by = cy + 150 * math.sin(a)
                d.ellipse((bx - 8, by - 8, bx + 8, by + 8), fill=accent if k == idx % 6 else dim)
            return

        if scene_mode == 2:
            # Astrolabe / rotating timeline dial
            for r_idx, radius in enumerate((205, 145, 85)):
                d.ellipse((cx - radius, cy - radius, cx + radius, cy + radius), outline="#3a3248", width=4)
                a = global_progress * math.pi * (3 if r_idx % 2 == 0 else -3)
                d.line(
                    (cx - radius * math.cos(a), cy - radius * math.sin(a), cx + radius * math.cos(a), cy + radius * math.sin(a)),
                    fill=secondary if r_idx else accent,
                    width=3,
                )
            for tick in range(12):
                a = tick * math.pi / 6
                tx, ty = cx + 205 * math.cos(a), cy + 205 * math.sin(a)
                d.ellipse((tx - 6, ty - 6, tx + 6, ty + 6), fill=accent if tick <= (idx % 12) else dim)
            return

        if scene_mode == 3:
            # Multi-wave frequency interference & orbiting pulse
            for wave_idx in range(3):
                pts = []
                for x in range(120, 961, 20):
                    y = cy + (wave_idx - 1) * 58 + 52 * math.sin((x * 0.016) + global_progress * 12 + wave_idx)
                    pts.append((x, y))
                d.line(pts, fill=accent if wave_idx == 1 else secondary, width=4)
            orb_x = cx + 240 * math.cos(global_progress * 6.28 * 2.5)
            orb_y = cy + 95 * math.sin(global_progress * 6.28 * 2.5)
            d.ellipse((orb_x - 16, orb_y - 16, orb_x + 16, orb_y + 16), fill=WHITE)
            return

        # scene_mode == 4: Dynamic neural / geometric constellation mesh
        nodes = [
            (cx + int(230 * math.cos(k * math.pi / 4 + global_progress * 3)), cy + int(175 * math.sin(k * math.pi / 4 + global_progress * 3)))
            for k in range(8)
        ]
        for i, p1 in enumerate(nodes):
            for p2 in nodes[i + 1 :]:
                d.line((p1, p2), fill="#1b3a4f", width=2)
        active = idx % len(nodes)
        for i, (nx, ny) in enumerate(nodes):
            col = accent if i == active else (secondary if i == (active + 3) % len(nodes) else "#305569")
            r = 16 if i == active else 10
            d.ellipse((nx - r, ny - r, nx + r, ny + r), fill=col)
        d.ellipse((cx - 22, cy - 22, cx + 22, cy + 22), fill=accent)
        return

    lo, hi, guess, label = [
        (1, 15, 0, "TARGET   /   13"), (1, 15, 8, "01     CHECK THE MIDDLE"),
        (1, 15, 8, "01     8 < 13"), (9, 15, 12, "02     12 < 13"),
        (13, 15, 14, "03     14 > 13"), (13, 13, 13, "04     MATCH"),
        (13, 13, 13, "BINARY SEARCH"),
    ][min(idx, 6)]
    d.text((90, 693), label, fill=MINT, font=font(44))
    for n in range(1, 16):
        alive = lo <= n <= hi
        selected = n == guess
        if idx in (2, 3, 4) and t > .43 + .025 * abs(n - guess):
            alive &= n > guess if guess < 13 else n < guess
        col = MINT if selected else "#305569"
        if not alive:
            col = "#132636"
        x = 90 + 174 * ((n - 1) % 5)
        y = 815 + 131 * ((n - 1) // 5)
        lift = int(12 * math.sin(t * math.pi)) if selected and alive else 0
        d.rounded_rectangle((x, y - lift, x + 158, y + 114 - lift), 22, fill=col)
        d.text(
            (x + 79, y + 52 - lift),
            str(n),
            anchor="mm",
            font=font(55),
            fill=("#446071" if not alive else BG if selected else WHITE),
        )


def draw_example(d, text, progress):
    digits = re.findall(r"\d+", text)
    if not digits:
        return False
    n = int(
        digits[1]
        if text.startswith("A stack")
        else digits[-1]
        if text.startswith("An uncompressed")
        else digits[0]
    )
    if not 8 <= n <= 15:
        return False
    k = min(n, int(progress * n) + 1)
    if text.startswith("An unsigned"):
        label = f"{k} bits   /   {2**k:,} values"
        for i in range(n):
            x, y = 90 + i % 8 * 109, 840 + i // 8 * 135
            d.rounded_rectangle((x, y, x + 93, y + 108), 12, fill=MINT if i < k else "#284352")
            if i < k:
                d.text((x + 46, y + 50), str(int(progress * 64) >> (k - i - 1) & 1), anchor="mm", font=font(54), fill=BG)
    elif text.startswith("A complete"):
        label = f"{k} devices   /   {k*(k-1)//2} links"
        points = [(530 + 310 * math.sin(i * 2 * math.pi / n), 975 + 195 * math.cos(i * 2 * math.pi / n)) for i in range(n)]
        for i, point in enumerate(points[:k]):
            for other in points[:i]:
                d.line([point, other], fill="#417383", width=3)
        for x, y in points[:k]:
            d.ellipse((x - 14, y - 14, x + 14, y + 14), fill=MINT)
    elif text.startswith(("A raw", "A square", "With equal")):
        cache = text.startswith("With equal")
        rows, cols = (4, 5) if cache else (n, n)
        size = 410 // rows
        label = (
            f"{n} / 20 hits   =   {n*5}%"
            if cache
            else (f"{n} x {n} x 3   =   {n*n*3} bytes" if text.startswith("A raw") else f"3 x 3 filter   /   {n-2} x {n-2} output")
        )
        pos = int(progress * (n - 2) ** 2) % (n - 2) ** 2
        for i in range(rows):
            for j in range(cols):
                x, y = 530 - cols * size // 2 + j * size, 780 + i * size
                active = i * cols + j < n if cache else i < k
                if text.startswith("A square"):
                    active = 0 <= i - pos // (n - 2) < 3 and 0 <= j - pos % (n - 2) < 3
                d.rectangle((x, y, x + size - 4, y + size - 4), fill=MINT if active else "#284352")
    elif text.startswith(("A file", "An uncompressed", "A binary")):
        if text.startswith("A binary"):
            label = f"{k} levels   /   {2**k-1:,} nodes"
        elif text.startswith("A file"):
            label = f"{k} seconds   /   {k} MB sent"
        else:
            label = f"{k} seconds   /   {32000*k:,} bytes"
        width = 840 // n
        for i in range(n):
            x = 105 + i * width
            ratio = 2 ** (i + 1 - n) if text.startswith("A binary") else (i + 1) / n
            d.rectangle((x, 1160 - max(5, ratio * 355), x + width - 7, 1160), fill=MINT if i < k else "#284352")
    elif text.startswith("A circular"):
        k = int(progress * (n + 1)) % n
        label = f"Slot {k}   /   next {(k+1)%n}"
        for i in range(n):
            x, y = 530 + 350 * math.sin(i * 2 * math.pi / n), 990 - 185 * math.cos(i * 2 * math.pi / n)
            d.ellipse((x - 37, y - 37, x + 37, y + 37), fill=MINT if i == k else "#284352")
            d.text((x, y), str(i), fill=BG if i == k else WHITE, font=font(32), anchor="mm")
    elif text.startswith("A stack"):
        k = min(n, int(progress * (n + 2)) + 1) - int(progress >= n / (n + 2)) - int(progress >= (n + 1) / (n + 2))
        label = f"Stack top   /   {k}"
        for i in range(k):
            y = 1190 - i * 400 // n
            d.rectangle((300, y - 400 // n + 4, 760, y), fill=MINT if i == k - 1 else "#284352")
    else:
        return False
    d.text((530, 710), label, fill=WHITE, font=font(46), anchor="mm")
    return True


def render(story, output, *, prepared_audio=None):
    """Render a full-bleed 30 FPS vertical MP4 with continuous motion, sidechain BGM, and compact captions."""
    ffmpeg = os.getenv("FFMPEG_BIN") or shutil.which("ffmpeg") or r"C:\Program Files (x86)\EaseUS\Fixo\ffmpeg.exe"
    example = story == SAMPLE
    is_worked = bool(example or story.get("worked_example"))
    genre = str(story.get("genre", "explainer")).strip().lower()
    bg, accent, secondary, dim, genre_label = _theme_for_story(story)
    brand = os.getenv("CHANNEL_NAME", "Parallax Pulse").strip().upper()
    full_narration = str(story.get("narration", "")).strip()
    if not full_narration:
        raise ValueError("Missing narration")
    if not is_worked:
        validate_pre_render_package(story, 1080, 1920)
        full_narration = str(story.get("narration", "")).strip()

    output = Path(output).resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as temp:
        root = Path(temp)
        if prepared_audio is not None:
            voice_wav, timed_beats, total_dur, bgm_wav = prepared_audio
        else:
            voice, rate = _voice_for_genre(genre)
            voice_wav, timed_beats, total_dur = synthesize_continuous_speech(
                full_text=full_narration,
                root=root,
                ffmpeg=ffmpeg,
                voice=voice,
                rate=rate,
                fps=FPS,
                words_per_beat=4,
            )
            bgm_wav = prepare_background_music(
                duration_sec=max(total_dur, 2.0),
                genre=genre,
                root=root,
                ffmpeg=ffmpeg,
                base_dir=Path(__file__).resolve().parent.parent,
            )

        if not is_worked:
            from src.film import try_photo_story
            try:
                if try_photo_story(story, root, timed_beats, voice_wav, bgm_wav, total_dur, output):
                    return output
            except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
                logging.getLogger("auto_vid_gen").warning("Photo sequence unavailable (%s)", type(exc).__name__)

        # For regular Shorts (non-diagram), prefer real claim-free NASA/Wikimedia video clips when enabled!
        if not is_worked and prepared_audio is None and os.getenv("ENABLE_CLIP_FARM", "true").strip().lower() not in {"0", "false", "no", "off"}:
            from src.clip_farmer import assemble_kinetic_clip_video, fetch_claim_free_clips

            try:
                clips = fetch_claim_free_clips(
                    story.get("subject") or f"{story.get('topic', '')} {story.get('title', '')}",
                    root / "clips",
                    max_clips=4,
                )
            except (OSError, RuntimeError, ValueError) as exc:
                logging.getLogger("auto_vid_gen").warning("Footage search unavailable (%s)", type(exc).__name__)
                clips = []
            if clips:
                try:
                    assemble_kinetic_clip_video(
                        clips=clips,
                        voice_wav=voice_wav,
                        bgm_wav=bgm_wav,
                        timed_beats=timed_beats,
                        total_dur=total_dur,
                        output=output,
                        ffmpeg=ffmpeg,
                        root=root,
                        is_long=False,
                    )
                    story["media_sources"] = [c.credit for c in clips]
                    return output
                except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
                    logging.getLogger("auto_vid_gen").warning("Clip assembly unavailable (%s)", type(exc).__name__)

        if not is_worked:
            # Stock coverage is optional for illustrated explainers. Recheck the
            # complete render before the ordinary release checks run in main.
            from src.illustrated_shorts import MISSING, render_illustration
            try:
                if render_illustration(story, timed_beats, total_dur, voice_wav, output,
                                       ffmpeg, music=bgm_wav):
                    return output
            except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
                logging.getLogger("auto_vid_gen").warning("Illustration unavailable (%s)", type(exc).__name__)
            story["visual_review"] = story.get("visual_review") or MISSING
        # Keep the graphics pass for a local preview only when subject coverage is missing.
        total_frames = max(1, sum(b.frame_count for b in timed_beats))
        gl_stream: tuple[bytes, object] | None = None
        if not is_worked and os.getenv("ENABLE_STUDIO_GL", "true").strip().lower() not in {"0", "false", "no", "off"}:
            try:
                scene_name = str(story.get("visual_scene") or "").strip().lower()
                if scene_name not in SCENE_ARCHETYPES:
                    scene_name = pick_scene_for_story(str(story.get("topic") or story.get("title") or ""), genre)
                cam_motion = str(story.get("camera_motion") or "slow_orbit").strip().lower()
                if cam_motion not in CAMERA_MOTIONS:
                    cam_motion = "slow_orbit"
                pulse = compute_speech_pulse(voice_wav, FPS, total_frames)
                cand_iter = render_studio_frames(
                    width=1080,
                    height=1920,
                    fps=FPS,
                    beats=timed_beats,
                    title=str(story.get("title", "")),
                    scene_name=scene_name,
                    camera_motion=cam_motion,
                    accent_hex=accent,
                    secondary_hex=secondary,
                    speech_pulse=pulse,
                )
                first_gl = next(cand_iter, None)
                if first_gl is not None:
                    gl_stream = (first_gl, cand_iter)
            except Exception:
                gl_stream = None

        # Fetch full-bleed 1080x1920 Wikimedia visuals as fallback if GL shader stream is unavailable
        stage_images: list[Image.Image] = []
        if not is_worked and gl_stream is None:
            queries = [
                str(story.get("topic", "")),
                str(story.get("title", "")),
                str(story.get("subject", "")),
            ]
            img_paths = fetch_public_visuals(queries, root / "media", target_width=1080, target_height=1920, max_images=8)
            for p in img_paths:
                with Image.open(p) as im:
                    stage_images.append(im.copy())

        backdrop = create_gradient_backdrop(1080, 1920, bg, accent, secondary)
        audio_filter = build_voice_bgm_filter(voice_input_idx=1, bgm_input_idx=2, bgm_volume=0.16)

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
            "1080x1920",
            "-framerate",
            str(FPS),
            "-i",
            "-",
            "-i",
            str(voice_wav),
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
            "18",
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
            "preview.mp4",
        ]

        # Group every 2 beats into one continuous non-looping visual slot
        slot_total_frames: dict[int, int] = {}
        for idx, beat in enumerate(timed_beats):
            slot_id = idx // 2
            slot_total_frames[slot_id] = slot_total_frames.get(slot_id, 0) + beat.frame_count

        hook_frames = int(FPS * 2.5)
        with subprocess.Popen(cmd, stdin=subprocess.PIPE, cwd=root, **hidden_subprocess_kwargs()) as proc:
            if gl_stream is not None:
                first_gl, rest_gl = gl_stream
                proc.stdin.write(first_gl)
                for raw_frame in rest_gl:
                    proc.stdin.write(raw_frame)
            else:
                frame = 0
                last_slot_img: Image.Image | None = None
                last_photo_slot = -1
                slot_frame_cursor: dict[int, int] = {}
                for i, beat in enumerate(timed_beats):
                    photo_slot = i // 2
                    if is_worked:
                        base = card(
                            story["title"],
                            beat.text,
                            i,
                            len(timed_beats),
                            example,
                            story=story,
                            draw_caption=False,
                            backdrop=backdrop,
                        )
                    else:
                        base = backdrop

                    use_photo = bool(stage_images) and not is_worked
                    active_img = stage_images[photo_slot % len(stage_images)] if use_photo else None
                    prev_for_fade = (
                        last_slot_img
                        if (active_img is not None and photo_slot != last_photo_slot and last_photo_slot >= 0 and last_slot_img is not None)
                        else None
                    )

                    for j in range(beat.frame_count):
                        t_sec = frame / float(FPS)
                        global_progress = frame / total_frames
                        local_progress = j / max(1, beat.frame_count)
                        cur_slot_frame = slot_frame_cursor.get(photo_slot, 0)
                        slot_dur_frames = max(1, slot_total_frames.get(photo_slot, beat.frame_count))
                        continuous_slot_progress = cur_slot_frame / float(slot_dur_frames)

                        if is_worked:
                            image = base.copy()
                            d = ImageDraw.Draw(image)
                            draw_example(d, story.get("worked_example", ""), (i + local_progress) / len(timed_beats))
                            draw_karaoke_caption(
                                d,
                                beat=beat,
                                t_sec=t_sec,
                                box_x=84,
                                box_y=1310,
                                max_width=912,
                                max_lines=2,
                                start_size=54,
                                min_size=30,
                                line_spacing=1.20,
                                font_fn=font,
                                active_hex=accent,
                                spoken_hex=WHITE,
                                upcoming_hex=dim,
                                center=True,
                            )
                            draw_audio_visualizer(
                                d,
                                x0=120,
                                y_mid=1612,
                                width=840,
                                bar_count=32,
                                t_sec=t_sec,
                                accent_hex=accent,
                                secondary_hex=secondary,
                                max_half_height=12,
                            )
                            d.line((90, 1654, 90 + 900 * (frame + 1) / total_frames, 1654), fill=accent, width=8)
                        else:
                            if active_img is not None:
                                kb = ken_burns_crop(active_img, 1080, 1920, progress=continuous_slot_progress, variant=photo_slot)
                                bg_frame = blend_crossfade(prev_for_fade, kb, frame_in_slot=cur_slot_frame, transition_frames=10).copy()
                                last_slot_img = bg_frame.copy()
                                last_photo_slot = photo_slot
                            else:
                                bg_frame = backdrop.copy()
                                d_bg = ImageDraw.Draw(bg_frame)
                                animate(d_bg, i, local_progress, False, story=story, global_progress=global_progress)
                            ov = build_minimal_overlay(
                                width=1080,
                                height=1920,
                                title=str(story.get("title", "")),
                                beat=beat,
                                t_sec=t_sec,
                                frame_idx=frame,
                                fps=FPS,
                                accent_hex=accent,
                                show_subscribe_cta=(frame >= max(int(FPS * 2.8), total_frames - int(FPS * 3.5))),
                            )
                            image = Image.alpha_composite(bg_frame.convert("RGBA"), ov).convert("RGB")
                        frame += 1
                        slot_frame_cursor[photo_slot] = cur_slot_frame + 1
                        proc.stdin.write(image.tobytes())
            proc.stdin.close()
            if proc.wait():
                raise RuntimeError("FFmpeg failed")
        (root / "preview.mp4").replace(output)
    audit_rendered_video(output, 1080, 1920, ffmpeg, min_duration_sec=total_dur - 0.25)
    return output


if __name__ == "__main__":
    story = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8")) if len(sys.argv) > 1 else SAMPLE
    print(render(story, "output/preview.mp4"))
