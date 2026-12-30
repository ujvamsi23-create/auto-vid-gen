"""Local voiceover synthesis (Kokoro-82M / Piper TTS) and Faster-Whisper SRT generation."""

from __future__ import annotations

import gc
import logging
import subprocess
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import soundfile as sf
import torch

from src.config import Settings
from src.process_utils import hidden_subprocess_kwargs


@dataclass
class AudioArtifacts:
    """Paths and timing metrics produced by the audio stage."""

    wav_path: Path
    srt_path: Path
    duration_sec: float


def _format_srt_timestamp(seconds: float) -> str:
    millis_total = max(0, int(round(seconds * 1000)))
    hours, rem = divmod(millis_total, 3_600_000)
    minutes, rem = divmod(rem, 60_000)
    secs, millis = divmod(rem, 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{millis:03d}"


def _clear_torch_memory() -> None:
    gc.collect()
    if torch.cuda.is_available():
        torch.cuda.empty_cache()
        torch.cuda.ipc_collect()


class AudioGenerator:
    """Generates local TTS narration and word-aligned SRT captions sequentially."""

    def __init__(self, settings: Settings, logger: logging.Logger) -> None:
        self.settings = settings
        self.logger = logger

    def _synthesize_kokoro(self, text: str, output_wav: Path) -> None:
        from kokoro import KPipeline

        device = "cuda" if torch.cuda.is_available() else "cpu"
        pipeline = None
        try:
            self.logger.info("Loading Kokoro-82M TTS on %s (voice=%s)", device, self.settings.kokoro_voice)
            pipeline = KPipeline(lang_code=self.settings.kokoro_lang_code, device=device)
            chunks: list[np.ndarray] = []
            for _, _, audio in pipeline(text, voice=self.settings.kokoro_voice, speed=1.02):
                if audio is not None:
                    chunks.append(np.asarray(audio, dtype=np.float32))
            if not chunks:
                raise RuntimeError("Kokoro TTS produced zero audio chunks.")
            combined = np.concatenate(chunks)
            # Peak-normalize softly to -1 dBFS to avoid clipping before FFmpeg loudnorm.
            peak = float(np.max(np.abs(combined)))
            if peak > 0:
                combined = (combined / peak) * 0.89
            sf.write(str(output_wav), combined, 24000, subtype="PCM_16")
        finally:
            del pipeline
            _clear_torch_memory()

    def _synthesize_piper(self, text: str, output_wav: Path) -> None:
        if not self.settings.piper_model_path:
            raise ValueError("PIPER_MODEL_PATH must be set when TTS_ENGINE=piper")
        cmd = [
            self.settings.piper_bin,
            "--model",
            self.settings.piper_model_path,
            "--output_file",
            str(output_wav),
        ]
        self.logger.info("Synthesizing voiceover with Piper TTS")
        subprocess.run(cmd, input=text, text=True, check=True, **hidden_subprocess_kwargs())

    def _transcribe_to_srt(self, wav_path: Path, srt_path: Path, max_words_per_cue: int = 4) -> None:
        from faster_whisper import WhisperModel

        device = "cuda" if torch.cuda.is_available() else "cpu"
        compute_type = self.settings.whisper_compute_type
        if compute_type == "auto":
            compute_type = "float16" if device == "cuda" else "int8"

        model = None
        try:
            self.logger.info("Loading Faster-Whisper (%s, %s/%s)", self.settings.whisper_model_size, device, compute_type)
            model = WhisperModel(self.settings.whisper_model_size, device=device, compute_type=compute_type)
            segments, _ = model.transcribe(str(wav_path), word_timestamps=True, beam_size=5)

            words: list[tuple[str, float, float]] = []
            for segment in segments:
                if not segment.words:
                    continue
                for w in segment.words:
                    token = w.word.strip()
                    if token:
                        words.append((token, float(w.start), float(w.end)))

            if not words:
                raise RuntimeError("Faster-Whisper extracted zero timestamped words from narration.")

            cues: list[str] = []
            cue_index = 1
            for i in range(0, len(words), max_words_per_cue):
                group = words[i : i + max_words_per_cue]
                start_ts = _format_srt_timestamp(group[0][1])
                end_ts = _format_srt_timestamp(max(group[-1][2], group[0][1] + 0.35))
                caption_line = " ".join(item[0] for item in group).upper()
                cues.append(f"{cue_index}\n{start_ts} --> {end_ts}\n{caption_line}\n")
                cue_index += 1

            srt_path.write_text("\n".join(cues), encoding="utf-8")
            self.logger.info("Generated %d high-retention caption cues at %s", len(cues), srt_path)
        finally:
            del model
            _clear_torch_memory()

    def generate(self, narration: str, work_dir: Path) -> AudioArtifacts:
        """Synthesize voiceover WAV and generate word-timed SRT subtitles."""
        from src.public_copy import require_clean_speech
        require_clean_speech(narration)
        work_dir.mkdir(parents=True, exist_ok=True)
        wav_path = work_dir / "narration.wav"
        srt_path = work_dir / "subtitles.srt"

        if self.settings.tts_engine == "piper":
            self._synthesize_piper(narration, wav_path)
        else:
            self._synthesize_kokoro(narration, wav_path)

        info = sf.info(str(wav_path))
        duration_sec = float(info.duration)
        self.logger.info("Voiceover WAV generated: %.2fs (%s)", duration_sec, wav_path)

        self._transcribe_to_srt(wav_path, srt_path)
        return AudioArtifacts(wav_path=wav_path, srt_path=srt_path, duration_sec=duration_sec)
