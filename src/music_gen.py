"""Studio-textured musical background synthesizer, custom BGM loader, and sidechain vocal mix filter."""

from __future__ import annotations

import os
import random
import subprocess
import wave
from pathlib import Path

import numpy as np

from src.process_utils import hidden_subprocess_kwargs


# Expressive jazz/cinematic chord voicings (Hz) grouped by mood.
PROGRESSIONS: dict[str, tuple[float, list[tuple[float, ...]]]] = {
    "sci-fi": (
        4.2,
        [
            (220.00, 261.63, 329.63, 392.00, 493.88),  # Am9
            (174.61, 220.00, 261.63, 329.63, 392.00),  # Fmaj9
            (146.83, 174.61, 220.00, 261.63, 329.63),  # Dm9
            (164.81, 196.00, 246.94, 293.66, 392.00),  # Em7
        ],
    ),
    "mystery": (
        4.5,
        [
            (146.83, 174.61, 220.00, 261.63, 329.63),  # Dm9
            (116.54, 174.61, 220.00, 261.63, 349.23),  # Bbmaj7(#11)
            (196.00, 233.08, 293.66, 349.23, 440.00),  # Gm9
            (220.00, 261.63, 329.63, 415.30, 493.88),  # Am(maj9) tension
        ],
    ),
    "history": (
        4.0,
        [
            (130.81, 196.00, 246.94, 293.66, 329.63),  # Cmaj9
            (196.00, 246.94, 293.66, 329.63, 392.00),  # G6/9
            (220.00, 261.63, 329.63, 392.00, 493.88),  # Am9
            (174.61, 220.00, 261.63, 329.63, 392.00),  # Fmaj9
        ],
    ),
    "geopolitics": (
        4.4,
        [
            (146.83, 220.00, 261.63, 329.63, 349.23),  # Dm11
            (196.00, 246.94, 293.66, 349.23, 440.00),  # G9sus4
            (130.81, 196.00, 246.94, 293.66, 329.63),  # Cmaj9
            (164.81, 196.00, 246.94, 293.66, 329.63),  # Em7
        ],
    ),
    "comedy": (
        3.2,
        [
            (196.00, 246.94, 293.66, 329.63, 440.00),  # G6/9 upbeat
            (164.81, 196.00, 246.94, 293.66, 392.00),  # Em7
            (130.81, 196.00, 246.94, 293.66, 329.63),  # Cmaj9
            (146.83, 220.00, 261.63, 329.63, 392.00),  # D9sus
        ],
    ),
}


def build_voice_bgm_filter(voice_input_idx: int = 1, bgm_input_idx: int = 2, bgm_volume: float = 0.085) -> str:
    """Return a clean stereo broadcast mix filter: warm centered voice + wide ducked studio BGM."""
    return (
        f"[{voice_input_idx}:a]aresample=48000,highpass=f=68,"
        "loudnorm=I=-17:TP=-2:LRA=9,aresample=48000,"
        "pan=stereo|c0=c0|c1=c0,asplit=2[voice][voice_sc];"
        f"[{bgm_input_idx}:a]aresample=48000,aformat=channel_layouts=stereo,"
        f"highpass=f=45,volume={bgm_volume:.3f}[bgm_raw];"
        "[bgm_raw][voice_sc]sidechaincompress=threshold=0.068:ratio=2:attack=35:release=510[bgm_ducked];"
        "[voice][bgm_ducked]amix=inputs=2:duration=first:normalize=0,"
        "loudnorm=I=-15:TP=-1.5:LRA=9,aresample=48000[aout]"
    )


def _warm_rhodes_tone(freq: float, t: np.ndarray, warmth: float = 0.25) -> np.ndarray:
    """Generate a mellow Rhodes-style fundamental + soft 2nd/3rd harmonics with slight vibrato."""
    lfo = 1.0 + 0.0018 * np.sin(2.0 * np.pi * 2.4 * t)
    f = freq * lfo
    base = np.sin(2.0 * np.pi * f * t)
    h2 = warmth * np.sin(2.0 * np.pi * (2.0 * f) * t) * np.exp(-1.4 * t)
    h3 = (warmth * 0.35) * np.sin(2.0 * np.pi * (3.0 * f) * t) * np.exp(-2.8 * t)
    return base + h2 + h3


def generate_ambient_music(duration_sec: float, genre: str, out_wav: Path, sample_rate: int = 48000) -> Path:
    """Synthesize a rich 48 kHz stereo felt-piano / warm Rhodes progression + subtle shimmer."""
    total_samples = max(sample_rate, int(round(duration_sec * sample_rate)))
    left = np.zeros(total_samples, dtype=np.float32)
    right = np.zeros(total_samples, dtype=np.float32)

    key = genre.strip().lower()
    if key in {"cosmos", "future-tech", "psychology", "explainer"}:
        prog_key = "sci-fi"
    elif key in {"current_affairs"}:
        prog_key = "geopolitics"
    elif key in {"comedy", "clip_short", "clip_long", "comedy_skit"}:
        prog_key = "comedy"
    else:
        prog_key = key if key in PROGRESSIONS else "history"

    bar_sec, chords = PROGRESSIONS[prog_key]
    num_bars = max(1, int(np.ceil(duration_sec / bar_sec)))

    for bar in range(num_bars):
        start_s = bar * bar_sec
        end_s = min(duration_sec, (bar + 1) * bar_sec)
        i0 = int(start_s * sample_rate)
        i1 = int(end_s * sample_rate)
        if i1 <= i0:
            continue
        seg_len = i1 - i0
        lt = np.linspace(0.0, end_s - start_s, seg_len, endpoint=False, dtype=np.float32)
        chord = chords[bar % len(chords)]

        # Warm electric piano swell per chord bar
        atk = min(int(0.28 * sample_rate), seg_len // 4)
        rel = min(int(0.75 * sample_rate), seg_len // 3)
        env = np.exp(-0.22 * lt).astype(np.float32)
        if atk > 0:
            env[:atk] *= np.linspace(0.0, 1.0, atk, dtype=np.float32)
        if rel > 0:
            env[-rel:] *= np.linspace(1.0, 0.18, rel, dtype=np.float32)

        # Centered sub-octave bass root + stereo-chorused chord pad
        bass = 0.28 * np.sin(2.0 * np.pi * (chord[0] * 0.5) * lt) * np.exp(-0.35 * lt)
        pad_l = np.zeros(seg_len, dtype=np.float32)
        pad_r = np.zeros(seg_len, dtype=np.float32)
        for voice_idx, freq in enumerate(chord):
            tone_l = 0.13 * _warm_rhodes_tone(freq * 1.0018, lt, warmth=0.20)
            tone_r = 0.13 * _warm_rhodes_tone(freq * 0.9982, lt, warmth=0.22)
            pan = 0.38 if voice_idx % 2 == 0 else 0.62
            pad_l += tone_l * (1.0 - pan * 0.35)
            pad_r += tone_r * (0.65 + pan * 0.35)
        left[i0:i1] += (bass + pad_l) * env
        right[i0:i1] += (bass + pad_r) * env

        # Soft pulsing felt-piano motif gently panned across the stereo field
        motif_order = (0, 2, 1, 3, 4, 2) if prog_key == "comedy" else (0, 2, 4, 3)
        step_sec = bar_sec / len(motif_order)
        for step_idx, note_idx in enumerate(motif_order):
            note_freq = chord[note_idx % len(chord)]
            note_start_s = start_s + step_idx * step_sec
            if note_start_s >= duration_sec - 0.25:
                break
            n0 = int(note_start_s * sample_rate)
            note_dur = min(1.65, duration_sec - note_start_s)
            n_len = int(note_dur * sample_rate)
            if n_len <= 120 or n0 + n_len > total_samples:
                continue
            nt = np.linspace(0.0, note_dur, n_len, endpoint=False, dtype=np.float32)
            p_atk = min(int(0.018 * sample_rate), n_len // 5)
            p_env = np.exp(-3.1 * nt).astype(np.float32)
            if p_atk > 0:
                p_env[:p_atk] *= np.linspace(0.0, 1.0, p_atk, dtype=np.float32)
            note_tone = 0.20 * _warm_rhodes_tone(note_freq * 2.0, nt, warmth=0.28) * p_env
            pan_r = 0.32 if step_idx % 2 == 0 else 0.68
            left[n0 : n0 + n_len] += note_tone * (1.0 - pan_r) * 1.15
            right[n0 : n0 + n_len] += note_tone * pan_r * 1.15

    # Gentle organic soft-clipping warmth + master fade-in/out
    stereo = np.column_stack([np.tanh(left * 0.9), np.tanh(right * 0.9)]).astype(np.float32)
    fade_in = min(int(1.0 * sample_rate), total_samples // 5)
    fade_out = min(int(2.2 * sample_rate), total_samples // 3)
    if fade_in > 0:
        stereo[:fade_in] *= np.linspace(0.0, 1.0, fade_in, dtype=np.float32)[:, None]
    if fade_out > 0:
        stereo[-fade_out:] *= np.linspace(1.0, 0.0, fade_out, dtype=np.float32)[:, None]

    peak = float(np.max(np.abs(stereo)))
    if peak > 0:
        stereo = (stereo / peak) * 0.70

    pcm = np.clip(stereo * 32767.0, -32767, 32767).astype("<i2")
    with wave.open(str(out_wav), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm.tobytes())
    return out_wav


def prepare_background_music(
    duration_sec: float,
    genre: str,
    root: Path,
    ffmpeg: str,
    base_dir: Path | None = None,
) -> Path:
    """Prefer an explicit track, then a recorded score. Never synthesize an emergency bed."""
    out_wav = root / "bgm.wav"
    bgm_override = os.getenv("BGM_PATH", "").strip()
    candidates: list[Path] = []
    if bgm_override and Path(bgm_override).is_file():
        candidates.append(Path(bgm_override))
    if not candidates:
        base_dir = base_dir or Path(__file__).resolve().parents[1]
        bgm_dir = base_dir / "assets" / "bgm"
        if bgm_dir.is_dir():
            candidates.extend(
                p for p in bgm_dir.iterdir()
                if p.is_file() and p.suffix.lower() in {".mp3", ".wav", ".m4a", ".ogg", ".flac"}
            )
    if candidates:
        default = "earthlight.m4a" if duration_sec > 75 else "quiet-orbit.m4a"
        preferred = [track for track in candidates if track.name == default]
        chosen = random.choice(preferred or candidates)
        fade_start = max(0.0, duration_sec - 2.5)
        subprocess.run(
            [
                ffmpeg,
                "-y",
                "-loglevel",
                "error",
                "-stream_loop",
                "-1",
                "-i",
                str(chosen),
                "-t",
                f"{duration_sec:.2f}",
                "-af",
                f"loudnorm=I=-18:TP=-2:LRA=8,afade=t=in:st=0:d=0.3,afade=t=out:st={fade_start:.2f}:d=2.2",
                "-ar",
                "48000",
                "-ac",
                "2",
                "-c:a",
                "pcm_s16le",
                str(out_wav),
            ],
            check=True,
            **hidden_subprocess_kwargs(),
        )
        return out_wav

    raise FileNotFoundError("Set BGM_PATH or install a licensed score in assets/bgm")
