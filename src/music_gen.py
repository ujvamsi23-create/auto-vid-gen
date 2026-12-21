"""Procedural cinematic ambient music synthesizer & custom BGM loader (zero buzz/static)."""

from __future__ import annotations

import os
import random
import subprocess
import wave
from pathlib import Path

import numpy as np


# Musical chord progressions (root + triad/7th in Hz) for warm, non-intrusive background beds.
PROGRESSIONS: dict[str, list[tuple[float, ...]]] = {
    "sci-fi": [
        (220.00, 261.63, 329.63, 392.00),  # Am7
        (174.61, 220.00, 261.63, 329.63),  # Fmaj7
        (130.81, 196.00, 261.63, 329.63),  # Cmaj7
        (196.00, 246.94, 293.66, 392.00),  # G6
    ],
    "mystery": [
        (146.83, 174.61, 220.00, 261.63),  # Dm7
        (116.54, 174.61, 233.08, 293.66),  # Bbmaj7
        (196.00, 233.08, 293.66, 349.23),  # Gm7
        (220.00, 277.18, 329.63, 440.00),  # A
    ],
    "history": [
        (130.81, 196.00, 261.63, 329.63),  # Cmaj7
        (196.00, 246.94, 293.66, 392.00),  # G
        (220.00, 261.63, 329.63, 440.00),  # Am
        (174.61, 220.00, 261.63, 349.23),  # F
    ],
    "geopolitics": [
        (146.83, 220.00, 261.63, 329.63),  # Dm9
        (196.00, 246.94, 293.66, 349.23),  # G7sus
        (130.81, 196.00, 261.63, 329.63),  # Cmaj7
        (164.81, 196.00, 246.94, 329.63),  # Em7
    ],
}


def generate_ambient_music(duration_sec: float, genre: str, out_wav: Path, sample_rate: int = 48000) -> Path:
    """Synthesize a clean, warm musical pad + soft plucked arpeggio bed with ADSR envelopes."""
    total_samples = max(sample_rate, int(round(duration_sec * sample_rate)))
    t = np.linspace(0.0, duration_sec, total_samples, endpoint=False, dtype=np.float32)
    mix = np.zeros(total_samples, dtype=np.float32)

    key = genre.strip().lower()
    if key in {"cosmos", "future-tech", "psychology", "explainer"}:
        chords = PROGRESSIONS["sci-fi"]
    elif key in {"current_affairs"}:
        chords = PROGRESSIONS["geopolitics"]
    else:
        chords = PROGRESSIONS.get(key, PROGRESSIONS["history"])

    bar_sec = 4.0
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

        # Smooth pad envelope (0.6s swell in, gentle release at bar end)
        atk = min(int(0.6 * sample_rate), seg_len // 3)
        rel = min(int(0.8 * sample_rate), seg_len // 3)
        env = np.ones(seg_len, dtype=np.float32)
        if atk > 0:
            env[:atk] = np.linspace(0.0, 1.0, atk, dtype=np.float32)
        if rel > 0:
            env[-rel:] = np.linspace(1.0, 0.25, rel, dtype=np.float32)

        # Warm sub-octave bass + lush pure-tone chord pad (no harsh harmonics/buzz)
        pad = 0.28 * np.sin(2.0 * np.pi * (chord[0] * 0.5) * lt)
        for freq in chord:
            pad += 0.16 * np.sin(2.0 * np.pi * freq * lt)
            pad += 0.04 * np.sin(2.0 * np.pi * (freq * 1.003) * lt)  # subtle chorus warmth
        mix[i0:i1] += pad * env

        # Gentle melodic bell/piano plucks on beats inside the bar
        for step, note_freq in enumerate(chord):
            note_start_s = start_s + step * (bar_sec / len(chord))
            if note_start_s >= duration_sec - 0.3:
                break
            n0 = int(note_start_s * sample_rate)
            note_dur = min(1.8, duration_sec - note_start_s)
            n_len = int(note_dur * sample_rate)
            if n_len <= 100 or n0 + n_len > total_samples:
                continue
            nt = np.linspace(0.0, note_dur, n_len, endpoint=False, dtype=np.float32)
            p_atk = min(int(0.025 * sample_rate), n_len // 4)
            p_env = np.exp(-2.8 * nt).astype(np.float32)
            if p_atk > 0:
                p_env[:p_atk] *= np.linspace(0.0, 1.0, p_atk, dtype=np.float32)
            # Soft bell-piano tone (fundamental + gentle 2nd harmonic)
            pluck = (0.22 * np.sin(2.0 * np.pi * (note_freq * 2.0) * nt) + 0.05 * np.sin(2.0 * np.pi * (note_freq * 4.0) * nt)) * p_env
            mix[n0 : n0 + n_len] += pluck

    # Master fade-in (1.2s) and fade-out (2.5s) + gentle normalization
    fade_in = min(int(1.2 * sample_rate), total_samples // 4)
    fade_out = min(int(2.5 * sample_rate), total_samples // 3)
    if fade_in > 0:
        mix[:fade_in] *= np.linspace(0.0, 1.0, fade_in, dtype=np.float32)
    if fade_out > 0:
        mix[-fade_out:] *= np.linspace(1.0, 0.0, fade_out, dtype=np.float32)

    peak = float(np.max(np.abs(mix)))
    if peak > 0:
        mix = (mix / peak) * 0.65

    pcm = np.clip(mix * 32767.0, -32767, 32767).astype("<i2")
    with wave.open(str(out_wav), "wb") as wf:
        wf.setnchannels(1)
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
    """Use a custom track from assets/bgm if available, otherwise generate clean procedural music."""
    out_wav = root / "bgm.wav"
    bgm_override = os.getenv("BGM_PATH", "").strip()
    candidates: list[Path] = []
    if bgm_override and Path(bgm_override).is_file():
        candidates.append(Path(bgm_override))
    if base_dir is not None:
        bgm_dir = base_dir / "assets" / "bgm"
        if bgm_dir.is_dir():
            candidates.extend(
                p for p in bgm_dir.iterdir()
                if p.is_file() and p.suffix.lower() in {".mp3", ".wav", ".m4a", ".ogg", ".flac"}
            )
    if candidates:
        chosen = random.choice(candidates)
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
                f"{duration_sec:.3f}",
                "-af",
                f"aresample=48000,afade=t=in:st=0:d=1.2,afade=t=out:st={fade_start:.2f}:d=2.5",
                "-ac",
                "1",
                "-c:a",
                "pcm_s16le",
                str(out_wav),
            ],
            check=True,
        )
        return out_wav

    return generate_ambient_music(duration_sec, genre, out_wav)
