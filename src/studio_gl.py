"""Hardware-accelerated OpenGL 3D PBR studio renderer with minimal kinetic typography."""

from __future__ import annotations

import logging
import math
import os
import sys
import wave
from pathlib import Path
from typing import Iterator

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from src.media_utils import TimedBeat


BASE_DIR = Path(__file__).resolve().parent.parent
SCENE_ARCHETYPES = ("orbital_cosmos", "kinetic_monolith", "ocean_horizon", "neural_lattice", "terrain_grid")
CAMERA_MOTIONS = ("slow_orbit", "dolly_push", "flyover")


def default_scene_for_genre(genre: str) -> str:
    g = genre.strip().lower()
    if g in {"cosmos", "sci-fi"}:
        return "orbital_cosmos"
    if g in {"psychology", "future-tech", "explainer"}:
        return "neural_lattice"
    if g in {"geopolitics", "current_affairs"}:
        return "ocean_horizon"
    if g in {"history", "mythology"}:
        return "kinetic_monolith"
    return "terrain_grid"


def pick_scene_for_story(topic: str, genre: str) -> str:
    """Choose the best-fitting 3D environment from topic keywords before falling back to genre."""
    low = f"{topic} {genre}".lower()
    if any(k in low for k in ("ocean", "sea", "deep", "water", "ship", "coral", "wave", "maritime", "strait", "island")):
        return "ocean_horizon"
    if any(k in low for k in ("planet", "orbit", "space", "star", "galaxy", "moon", "mars", "cosmos", "solar", "nebula")):
        return "orbital_cosmos"
    if any(k in low for k in ("brain", "mind", "paradox", "psychology", "chip", "neural", "code", "compute", "algorithm", "ai")):
        return "neural_lattice"
    if any(k in low for k in ("history", "ancient", "roman", "stone", "monument", "empire", "bronze", "pyramid", "tower")):
        return "kinetic_monolith"
    return default_scene_for_genre(genre)


def compute_speech_pulse(wav_path: Path, fps: int, total_frames: int) -> list[float]:
    """Return smoothed 0..1 amplitude envelope aligned to video frames for audio-reactive 3D lighting."""
    try:
        with wave.open(str(wav_path), "rb") as wf:
            sr = wf.getframerate()
            ch = wf.getnchannels()
            raw = np.frombuffer(wf.readframes(wf.getnframes()), dtype="<i2").astype(np.float32)
        if ch > 1:
            raw = raw.reshape(-1, ch).mean(axis=1)
        raw = np.abs(raw) / 32768.0
        spf = max(1, int(round(sr / float(fps))))
        pulses: list[float] = []
        ema = 0.25
        for f in range(total_frames):
            s0 = f * spf
            seg = raw[s0 : s0 + spf]
            rms = float(np.sqrt(np.mean(seg * seg))) * 3.8 if seg.size else 0.1
            ema = 0.72 * ema + 0.28 * min(1.0, rms)
            pulses.append(round(min(1.0, max(0.15, ema)), 4))
        return pulses
    except Exception:
        return [0.45 for _ in range(total_frames)]


def _hex_to_vec3(hex_col: str) -> tuple[float, float, float]:
    clean = hex_col.strip().lstrip("#")
    if len(clean) != 6:
        return (0.22, 0.74, 0.97)
    return (int(clean[0:2], 16) / 255.0, int(clean[2:4], 16) / 255.0, int(clean[4:6], 16) / 255.0)


def _load_moderngl():
    for candidate in (BASE_DIR / ".runtime" / "gl", BASE_DIR.parent / "auto-vid-gen-lab" / ".runtime" / "gl"):
        if candidate.is_dir() and str(candidate) not in sys.path:
            sys.path.append(str(candidate))
    import moderngl  # type: ignore

    return moderngl


def _font(size: int, bold: bool = True) -> ImageFont.FreeTypeFont:
    win = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
    for name in (("segoeuib.ttf", "arialbd.ttf") if bold else ("segoeui.ttf", "arial.ttf")):
        p = win / name
        if p.is_file():
            return ImageFont.truetype(str(p), size)
    return ImageFont.load_default()


def _wrap_clean(text: str, font_obj: ImageFont.FreeTypeFont, max_w: int) -> list[str]:
    lines: list[str] = []
    cur = ""
    for word in str(text or "").split():
        cand = f"{cur} {word}".strip()
        if cur and font_obj.getlength(cand) > max_w:
            lines.append(cur)
            cur = word
        else:
            cur = cand
    if cur:
        lines.append(cur)
    return lines or [""]


def draw_subscribe_badge(
    draw: ImageDraw.ImageDraw,
    width: int,
    height: int,
    accent_hex: str,
    alpha: int = 235,
) -> None:
    """Draw a minimal, non-intrusive Like & Subscribe pill clear of YouTube UI overlays."""
    is_vertical = height > width
    label = "Like & Subscribe  ·  Parallax Pulse"
    bf = _font(24 if is_vertical else 22, bold=True)
    text_w = int(bf.getlength(label))
    pill_w = text_w + 68
    pill_h = 48 if is_vertical else 44
    cx = width // 2 if is_vertical else (width - pill_w // 2 - 56)
    cy = int(height * 0.11) if is_vertical else int(height * 0.08)
    x0 = cx - pill_w // 2
    y0 = cy - pill_h // 2
    acc = tuple(int(c * 255) for c in _hex_to_vec3(accent_hex))
    draw.rounded_rectangle(
        (x0, y0, x0 + pill_w, y0 + pill_h),
        radius=pill_h // 2,
        fill=(10, 16, 30, min(215, alpha)),
        outline=acc + (min(220, alpha),),
        width=2,
    )
    dot_r = 7
    dx = x0 + 24
    draw.ellipse((dx - dot_r, cy - dot_r, dx + dot_r, cy + dot_r), fill=(239, 68, 68, alpha))
    draw.text((dx + 18, cy), label, font=bf, fill=(248, 250, 252, alpha), anchor="lm")


def build_subscribe_overlay_png(width: int, height: int, accent_hex: str, out_path: Path) -> Path:
    """Write a transparent full-frame PNG containing the closing Like & Subscribe pill."""
    ov = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    draw_subscribe_badge(ImageDraw.Draw(ov), width, height, accent_hex)
    ov.save(out_path, format="PNG")
    return out_path


def build_minimal_overlay(
    *,
    width: int,
    height: int,
    title: str,
    beat: TimedBeat,
    t_sec: float,
    frame_idx: int,
    fps: int,
    accent_hex: str,
    chapter_label: str = "",
    show_subscribe_cta: bool = False,
) -> Image.Image:
    """Create a transparent RGBA layer with tasteful minimal motion text (95% clear visuals)."""
    ov = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    d = ImageDraw.Draw(ov)

    is_vertical = height > width
    # Brief 2.6s opening title reveal with smooth ease-out slide and fade (NO opaque cards or clutter!)
    hook_end = fps * 2.6
    if frame_idx < hook_end and title.strip():
        u = frame_idx / float(max(1, hook_end))
        alpha_f = min(1.0, frame_idx / float(max(1, int(fps * 0.35)))) * min(1.0, (hook_end - frame_idx) / float(max(1, int(fps * 0.5))))
        alpha = max(0, min(255, int(255 * alpha_f)))
        slide_y = int((1.0 - min(1.0, u * 3.0)) * 22)
        title_size = 64 if is_vertical else 52
        tf = _font(title_size, bold=True)
        rows = _wrap_clean(title, tf, int(width * 0.80))[:2]
        y0 = (int(height * 0.16) if is_vertical else int(height * 0.14)) + slide_y
        # Subtle thin accent bar above headline
        acc_rgb = tuple(int(c * 255) for c in _hex_to_vec3(accent_hex)) + (alpha,)
        d.rectangle((width // 2 - 48, y0 - 20, width // 2 + 48, y0 - 15), fill=acc_rgb)
        for idx, row in enumerate(rows):
            ry = y0 + idx * int(title_size * 1.18)
            d.text((width // 2 + 2, ry + 3), row, font=tf, fill=(4, 8, 18, int(alpha * 0.82)), anchor="mt")
            d.text((width // 2, ry), row, font=tf, fill=(248, 250, 252, alpha), anchor="mt")

    # Optional subtle whisper chapter tag only during chapter transition (first 2.2s)
    if chapter_label and frame_idx < int(fps * 2.2):
        cf = _font(22, bold=True)
        d.text((int(width * 0.06), int(height * 0.06)), chapter_label.upper(), font=cf, fill=(226, 232, 240, 210), anchor="lt")

    if show_subscribe_cta and frame_idx >= hook_end:
        draw_subscribe_badge(d, width, height, accent_hex)

    # Ultra-clean shadow-backed floating karaoke caption (max 1-2 short lines, zero bulky boxes)
    raw_words = beat.text.split()
    if raw_words:
        if len(beat.word_timings) == len(raw_words):
            word_items = list(beat.word_timings)
        else:
            span = max(0.2, beat.end_sec - beat.start_sec) / len(raw_words)
            word_items = [(w, beat.start_sec + i * span, beat.start_sec + (i + 1) * span) for i, w in enumerate(raw_words)]

        cap_size = 52 if is_vertical else 38
        cf = _font(cap_size, bold=True)
        max_cap_w = int(width * 0.84)
        rows: list[list[tuple[str, float, float]]] = []
        cur_row: list[tuple[str, float, float]] = []
        cur_txt = ""
        for item in word_items:
            cand = f"{cur_txt} {item[0]}".strip()
            if cur_row and cf.getlength(cand) > max_cap_w:
                rows.append(cur_row)
                cur_row = [item]
                cur_txt = item[0]
            else:
                cur_row.append(item)
                cur_txt = cand
        if cur_row:
            rows.append(cur_row)

        space_w = cf.getlength(" ")
        base_y = int(height * (0.76 if is_vertical else 0.84))
        acc_rgb = tuple(int(c * 255) for c in _hex_to_vec3(accent_hex)) + (255,)
        for r_idx, row in enumerate(rows[:2]):
            line_str = " ".join(x[0] for x in row)
            line_w = cf.getlength(line_str)
            cx = (width - line_w) / 2.0
            cy = base_y + r_idx * int(cap_size * 1.24)
            for wi, (w_txt, ws, we) in enumerate(row):
                ww = cf.getlength(w_txt)
                is_active = ws <= t_sec <= we
                fill_col = acc_rgb if is_active else ((255, 255, 255, 248) if t_sec > we else (210, 222, 238, 225))
                # Soft crisp outline shadow ensures razor legibility directly over bright/dark 3D visuals
                d.text((cx, cy), w_txt, font=cf, fill=fill_col, anchor="lt", stroke_width=4, stroke_fill=(4, 8, 16, 225))
                cx += ww + (space_w if wi < len(row) - 1 else 0.0)

    return ov


def render_studio_frames(
    *,
    width: int,
    height: int,
    fps: int,
    beats: list[TimedBeat],
    title: str,
    scene_name: str,
    camera_motion: str,
    accent_hex: str,
    secondary_hex: str,
    speech_pulse: list[float] | None = None,
) -> Iterator[bytes]:
    """Stream 3D PBR OpenGL GPU frames with minimal floating kinetic captions."""
    gl = _load_moderngl()
    ctx = gl.create_standalone_context()
    log = logging.getLogger("auto_vid_gen")
    log.info("Studio 3D GPU renderer: %s (%s, %s)", ctx.info.get("GL_RENDERER", "OpenGL"), scene_name, camera_motion)

    try:
        frag_src = (Path(__file__).with_name("studio.frag")).read_text(encoding="utf-8")
        prog = ctx.program(
            vertex_shader="""#version 330
            out vec2 v_uv;
            void main() {
                vec2 pos = vec2(gl_VertexID == 1 ? 3.0 : -1.0, gl_VertexID == 2 ? 3.0 : -1.0);
                v_uv = pos * 0.5 + 0.5;
                gl_Position = vec4(pos, 0.0, 1.0);
            }""",
            fragment_shader=frag_src,
        )
        fbo = ctx.simple_framebuffer((width, height))
        fbo.use()
        quad = ctx.vertex_array(prog, [])

        earth_path = Path(__file__).with_name("earth_texture.jpg")
        if earth_path.is_file():
            with Image.open(earth_path) as im:
                rgb = im.convert("RGB")
                earth_tex = ctx.texture(rgb.size, 3, rgb.tobytes())
        else:
            earth_tex = ctx.texture((2, 2), 3, b"\x20\x60\xb0" * 4)
        earth_tex.repeat_x = True
        earth_tex.repeat_y = False
        earth_tex.use(0)

        scene_idx = SCENE_ARCHETYPES.index(scene_name) if scene_name in SCENE_ARCHETYPES else 0
        motion_idx = CAMERA_MOTIONS.index(camera_motion) if camera_motion in CAMERA_MOTIONS else 0
        prog["u_resolution"].value = (float(width), float(height))
        prog["u_scene"].value = scene_idx
        prog["u_motion"].value = motion_idx
        prog["u_accent"].value = _hex_to_vec3(accent_hex)
        prog["u_secondary"].value = _hex_to_vec3(secondary_hex)
        prog["u_earth"].value = 0
        prog["u_overlay"].value = 1

        total_frames = max(1, sum(b.frame_count for b in beats))
        frame_idx = 0
        for b_idx, beat in enumerate(beats):
            # Subtle scene morph every ~12 seconds so long videos stay visually fresh
            cur_scene = (scene_idx + (b_idx // 8)) % len(SCENE_ARCHETYPES)
            prog["u_scene"].value = cur_scene
            for _ in range(beat.frame_count):
                t_sec = frame_idx / float(fps)
                ov_img = build_minimal_overlay(
                    width=width,
                    height=height,
                    title=title,
                    beat=beat,
                    t_sec=t_sec,
                    frame_idx=frame_idx,
                    fps=fps,
                    accent_hex=accent_hex,
                    show_subscribe_cta=(frame_idx >= max(int(fps * 2.8), total_frames - int(fps * 3.5))),
                )
                ov_tex = ctx.texture(ov_img.size, 4, ov_img.tobytes())
                ov_tex.use(1)
                prog["u_time"].value = t_sec
                prog["u_progress"].value = frame_idx / float(total_frames)
                pulse_val = speech_pulse[frame_idx] if speech_pulse and frame_idx < len(speech_pulse) else (0.5 + 0.3 * math.sin(t_sec * 5.0))
                prog["u_pulse"].value = float(pulse_val)
                quad.render(vertices=3)
                ov_tex.release()
                frame_idx += 1
                raw = np.frombuffer(fbo.read(components=3, alignment=1), dtype=np.uint8).reshape((height, width, 3))
                yield raw[::-1].tobytes()
        earth_tex.release()
    finally:
        ctx.release()
