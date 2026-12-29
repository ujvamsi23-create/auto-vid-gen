"""FFmpeg 9:16 vertical assembly, Ken Burns motion effects, audio sync, and burned-in captions."""

from __future__ import annotations

import logging
import subprocess
from pathlib import Path

from src.config import Settings
from src.process_utils import hidden_subprocess_kwargs
from src.music_gen import build_voice_bgm_filter, prepare_background_music
from src.render_guardrails import audit_rendered_video, full_hd, probe_media_dimensions
from src.visual_gen import SceneAsset


def _escape_ffmpeg_filter_path(path: Path) -> str:
    """Escape file paths for FFmpeg libass/subtitles filter across Linux and Windows."""
    posix = path.resolve().as_posix()
    return posix.replace(":", "\\:").replace("'", "\\'")


class VideoEditor:
    """Assembles scene clips, voiceover audio, and SRT subtitles into a 1080x1920 MP4."""

    def __init__(self, settings: Settings, logger: logging.Logger) -> None:
        self.settings = settings
        self.logger = logger

    def _run_ffmpeg(self, args: list[str]) -> None:
        cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", *args]
        result = subprocess.run(cmd, capture_output=True, text=True, **hidden_subprocess_kwargs())
        if result.returncode != 0:
            raise RuntimeError(f"FFmpeg failed ({result.returncode}): {result.stderr.strip()}")

    def _probe_duration(self, media_path: Path) -> float:
        cmd = [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            str(media_path),
        ]
        result = subprocess.run(cmd, capture_output=True, text=True, check=True, **hidden_subprocess_kwargs())
        return float(result.stdout.strip())

    def _build_scene_clip(self, asset: SceneAsset, target_duration: float, out_clip: Path, index: int) -> None:
        w = self.settings.output_width
        h = self.settings.output_height
        if not full_hd(w, h) or not full_hd(*probe_media_dimensions(asset.path, "ffmpeg")):
            raise ValueError("Full HD source and output required for every scene")
        fps = self.settings.video_fps
        frames = max(1, int(round(target_duration * fps)))

        if asset.asset_type == "image":
            # Alternate subtle zoom-in and zoom-out across scenes for visual pattern interrupts.
            zoom_expr = (
                "min(zoom+0.0012,1.14)" if index % 2 == 0 else "if(eq(on,1),1.12,max(zoom-0.0010,1.0))"
            )
            pan_x = "iw/2-(iw/zoom/2)"
            pan_y = "ih/2-(ih/zoom/2)"
            vf = (
                f"scale={w * 2}:{h * 2}:force_original_aspect_ratio=increase,"
                f"crop={w * 2}:{h * 2},"
                f"zoompan=z='{zoom_expr}':x='{pan_x}':y='{pan_y}':d={frames}:s={w}x{h}:fps={fps},"
                "format=yuv420p"
            )
            self._run_ffmpeg(
                [
                    "-loop",
                    "1",
                    "-i",
                    str(asset.path),
                    "-t",
                    f"{target_duration:.3f}",
                    "-vf",
                    vf,
                    "-c:v",
                    "libx264",
                    "-preset",
                    "medium",
                    "-crf",
                    "18",
                    "-an",
                    str(out_clip),
                ]
            )
        else:
            clip_dur = self._probe_duration(asset.path)
            speed_factor = target_duration / max(clip_dur, 0.1)
            vf = (
                f"setpts={speed_factor:.4f}*PTS,"
                f"scale={w}:{h}:force_original_aspect_ratio=increase,"
                f"crop={w}:{h},fps={fps},format=yuv420p"
            )
            self._run_ffmpeg(
                [
                    "-i",
                    str(asset.path),
                    "-t",
                    f"{target_duration:.3f}",
                    "-vf",
                    vf,
                    "-c:v",
                    "libx264",
                    "-preset",
                    "medium",
                    "-crf",
                    "18",
                    "-an",
                    str(out_clip),
                ]
            )

    def render(
        self,
        *,
        run_id: str,
        assets: list[SceneAsset],
        wav_path: Path,
        srt_path: Path,
        audio_duration_sec: float,
        work_dir: Path,
    ) -> Path:
        """Render the final 1080x1920 30fps MP4 with synced narration and burned-in captions."""
        clips_dir = work_dir / "clips"
        clips_dir.mkdir(parents=True, exist_ok=True)

        # Proportionally scale scene budgets to match exact synthesized voiceover length.
        raw_total = sum(a.duration_seconds for a in assets) or float(len(assets) * 5)
        scale_ratio = (audio_duration_sec + 0.35) / raw_total

        clip_paths: list[Path] = []
        for idx, asset in enumerate(assets):
            scaled_dur = max(2.0, asset.duration_seconds * scale_ratio)
            clip_out = clips_dir / f"clip_{asset.scene_number:02d}.mp4"
            self.logger.info("Rendering scene %d clip (%.2fs) -> %s", asset.scene_number, scaled_dur, clip_out.name)
            self._build_scene_clip(asset, scaled_dur, clip_out, idx)
            clip_paths.append(clip_out)

        concat_manifest = work_dir / "concat.txt"
        concat_lines = [f"file '{clip.resolve().as_posix()}'" for clip in clip_paths]
        concat_manifest.write_text("\n".join(concat_lines), encoding="utf-8")

        stitched_video = work_dir / "stitched_silent.mp4"
        self._run_ffmpeg(
            [
                "-f",
                "concat",
                "-safe",
                "0",
                "-i",
                str(concat_manifest),
                "-c",
                "copy",
                str(stitched_video),
            ]
        )

        final_mp4 = self.settings.output_dir / f"{run_id}.mp4"
        escaped_srt = _escape_ffmpeg_filter_path(srt_path)
        subtitle_style = (
            "FontName=DejaVu Sans,FontSize=17,Bold=1,"
            "PrimaryColour=&H00FFFFFF,OutlineColour=&H00000000,"
            "BorderStyle=1,Outline=2,Shadow=1,Alignment=2,MarginV=120"
        )
        vf_subtitles = f"subtitles='{escaped_srt}':force_style='{subtitle_style}'"

        self.logger.info("Muxing audio, normalizing loudness, and burning captions -> %s", final_mp4)
        score = prepare_background_music(audio_duration_sec, "documentary", work_dir, "ffmpeg", self.settings.base_dir)
        self._run_ffmpeg(
            [
                "-i",
                str(stitched_video),
                "-i",
                str(wav_path),
                "-i",
                str(score),
                "-vf",
                vf_subtitles,
                "-filter_complex",
                build_voice_bgm_filter(1, 2, 0.16),
                "-map", "0:v",
                "-map", "[aout]",
                "-c:v",
                "libx264",
                "-preset",
                "medium",
                "-crf",
                "17",
                "-pix_fmt",
                "yuv420p",
                "-c:a",
                "aac",
                "-b:a",
                "256k",
                "-ar", "48000",
                "-shortest",
                "-movflags",
                "+faststart",
                str(final_mp4),
            ]
        )

        audit_rendered_video(final_mp4, self.settings.output_width, self.settings.output_height,
                             "ffmpeg", min_duration_sec=audio_duration_sec - 0.25)
        final_duration = self._probe_duration(final_mp4)
        self.logger.info("Final render verified: %s (%.2fs, %.2f MB)", final_mp4, final_duration, final_mp4.stat().st_size / (1024 * 1024))
        return final_mp4
