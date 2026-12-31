"""Master orchestrator and daemon runner for auto-vid-gen."""

from __future__ import annotations

import argparse
import json
import shutil
import signal
import sys
import time
import uuid
from functools import wraps
from pathlib import Path
from typing import Any, Callable, TypeVar

from datetime import datetime, timedelta

from src.api_server import start_dashboard_server
from src.catchup import acquire_pipeline_lock, retry_missed_uploads, run_startup_catchup
from src.clip_farmer import ClipFarmGenerator, render_clip_farm
from src.config import Settings, get_settings
from src.db import HistoryDB
from src.healthcheck import run_preflight, summarize_preflight
from src.logger import setup_logger
from src.longform_gen import LongformScriptGenerator
from src.longform_renderer import render_longform
from src.notifier import Notifier
from src.thumbnails import after_publish
from src.script_gen import ScriptGenerator
from src.storage_cleaner import cleanup_published_videos, delete_video_file
from src.uploader import Uploader


T = TypeVar("T")


def retry_with_backoff(
    max_attempts: int = 3,
    base_delay_sec: float = 5.0,
    logger_getter: Callable[[], Any] | None = None,
) -> Callable[[Callable[..., T]], Callable[..., T]]:
    """Decorator providing exponential backoff retries for transient failures."""

    def decorator(func: Callable[..., T]) -> Callable[..., T]:
        @wraps(func)
        def wrapper(*args: Any, **kwargs: Any) -> T:
            delay = base_delay_sec
            last_exc: Exception | None = None
            for attempt in range(1, max_attempts + 1):
                try:
                    return func(*args, **kwargs)
                except Exception as exc:
                    last_exc = exc
                    log = logger_getter() if logger_getter else None
                    if attempt == max_attempts:
                        if log:
                            log.error("%s failed permanently after %d attempts: %s", func.__name__, max_attempts, exc)
                        raise
                    if log:
                        log.warning(
                            "%s attempt %d/%d failed (%s). Retrying in %.1fs...",
                            func.__name__,
                            attempt,
                            max_attempts,
                            exc,
                            delay,
                        )
                    time.sleep(delay)
                    delay *= 2
            raise RuntimeError(f"Unexpected retry termination: {last_exc}")

        return wrapper

    return decorator


class PipelineRunner:
    """Executes the full end-to-end local video generation and upload workflow."""

    def __init__(self, settings: Settings, skip_upload: bool = False, video_format: str = "short") -> None:
        self.settings = settings
        self.skip_upload = skip_upload
        self.video_format = video_format
        self.logger = setup_logger(settings.logs_dir)
        self.db = HistoryDB(settings.db_path)
        self.script_gen = ScriptGenerator(settings, self.db, self.logger)
        self.longform_gen = LongformScriptGenerator(settings, self.db, self.logger)
        self.clip_farmer = ClipFarmGenerator(settings, self.db, self.logger)
        self.uploader = Uploader(settings, self.logger)
        self.notifier = Notifier(settings, self.logger)

    def _cleanup_workdir(self, work_dir: Path) -> None:
        if work_dir.exists() and self.settings.cleanup_tmp_on_success:
            shutil.rmtree(work_dir, ignore_errors=True)
            self.logger.info("Cleaned temporary workspace: %s", work_dir)

    def run_once(self) -> int:
        """Acquire pipeline lock and execute one complete video generation and publishing cycle."""
        with acquire_pipeline_lock(self.settings.data_dir / "pipeline.lock", logger=self.logger):
            return self._execute_once()

    def _execute_once(self) -> int:
        """Execute one complete video generation and publishing cycle."""
        minimum = 512 if self.settings.renderer == "windows" else 5120
        if shutil.disk_usage(self.settings.output_dir).free < minimum * 1024**2:
            self.logger.error("Insufficient free space for render")
            return 2
        if self.db.is_halted():
            self.logger.error(
                "Pipeline is halted pending manual review. Inspect logs/pipeline.log and run with --clear-halt."
            )
            return 2

        max_queued = int(getattr(self.settings, "max_queued_videos", 6) or 0)
        publishing_enabled = self.settings.enable_youtube_upload or self.settings.enable_instagram_upload
        if not self.skip_upload and publishing_enabled and max_queued > 0:
            queued_count = self.db.count_queued_unuploaded_videos()
            if queued_count >= max_queued:
                self.logger.info(
                    "Upload queue reached limit (%d/%d pending videos not uploaded); skipping generation.",
                    queued_count,
                    max_queued,
                )
                return 0

        run_id = str(uuid.uuid4())
        work_dir = self.settings.tmp_dir / run_id
        work_dir.mkdir(parents=True, exist_ok=True)
        self.logger.info("=== Starting pipeline run_id=%s ===", run_id)

        run_succeeded = False
        try:
            if self.video_format == "longform":
                # The generator retries individual segments and persists validated chapters.
                package = self.longform_gen.generate_longform_package(run_id)

                # Retry an interrupted encoder with the already reserved chapters.
                # Never repeat generation, reservation, or publication here.
                @retry_with_backoff(max_attempts=2, base_delay_sec=5.0, logger_getter=lambda: self.logger)
                def step_longform_render() -> Path:
                    return render_longform(package, self.settings.output_dir / f"{run_id}.mp4", self.settings)

                final_mp4 = step_longform_render()
            elif (self.video_format in {"clip_short", "clip_long"} and
                  (self.settings.data_dir / "creator_clips" / "original.enabled").is_file()):
                from src.original_comedy import prepare
                final_mp4 = self.settings.output_dir / f"{run_id}.mp4"
                package = prepare(self.settings, self.db, self.video_format, final_mp4, self.logger)
                if package is None:
                    self.logger.info("No cleared original recording for %s. Skipping this slot.", self.video_format)
                    run_succeeded = True
                    return 0
                self.db.reserve_episode(run_id, package)
            elif self.video_format in {"clip_short", "clip_long"}:
                package = self.clip_farmer.generate_package(run_id, video_format=self.video_format)
                final_mp4 = render_clip_farm(package, self.settings.output_dir / f"{run_id}.mp4", self.settings)
            else:
                @retry_with_backoff(max_attempts=2, base_delay_sec=5.0, logger_getter=lambda: self.logger)
                def step_script() -> dict[str, Any]:
                    return self.script_gen.generate_unique_package(run_id)

                package = step_script()

                if self.settings.renderer == "windows":
                    from src.preview import render
                    final_mp4 = render(package, self.settings.output_dir / f"{run_id}.mp4")
                elif self.settings.renderer == "diffusion":
                    from src.audio_gen import AudioGenerator
                    from src.visual_gen import VisualGenerator
                    from src.video_editor import VideoEditor
                    settings = self.settings
                    self.audio_gen = AudioGenerator(settings, self.logger)
                    self.visual_gen = VisualGenerator(settings, self.logger)
                    self.video_editor = VideoEditor(settings, self.logger)
                    @retry_with_backoff(max_attempts=2, base_delay_sec=5.0, logger_getter=lambda: self.logger)
                    def step_audio():
                        return self.audio_gen.generate(package["narration"], work_dir / "audio")

                    audio_artifacts = step_audio()

                    @retry_with_backoff(max_attempts=2, base_delay_sec=10.0, logger_getter=lambda: self.logger)
                    def step_visuals():
                        return self.visual_gen.generate_scenes(package["scenes"], work_dir / "visuals")

                    scene_assets = step_visuals()

                    final_mp4 = self.video_editor.render(
                        run_id=run_id,
                        assets=scene_assets,
                        wav_path=audio_artifacts.wav_path,
                        srt_path=audio_artifacts.srt_path,
                        audio_duration_sec=audio_artifacts.duration_sec,
                        work_dir=work_dir / "render",
                    )

                else:
                    raise ValueError("Unknown RENDERER")
            if not final_mp4.is_file() or final_mp4.stat().st_size < 1024:
                raise ValueError("Missing or empty video")
            (self.settings.data_dir / f"{run_id}.json").write_text(
                json.dumps(package, indent=2, ensure_ascii=False), encoding="utf-8")
            if self.skip_upload or not (self.settings.enable_youtube_upload or self.settings.enable_instagram_upload):
                self.db.update_episode(run_id, status="RENDERED_LOCAL", video_path=str(final_mp4))
                self.logger.info("Local render only. Final MP4 saved at %s", final_mp4)
                run_succeeded = True
                return 0

            from src.render_guardrails import editorial_issue
            issue = editorial_issue(package)
            if issue:
                self.db.update_episode(run_id, status="EDITORIAL_REVIEW", video_path=str(final_mp4),
                                       package=package, error_message=issue)
                self.logger.warning("Held %s for review (%s)", run_id, issue)
                run_succeeded = True
                return 0

            # Check the current cap after rendering and drain eligible older releases first.
            if self.settings.enable_youtube_upload and self.db.get_retryable_uploads():
                retry_missed_uploads(self)
            with acquire_pipeline_lock(self.settings.data_dir / "release.lock", logger=self.logger):
                if self.db.is_halted() or (self.settings.enable_youtube_upload and (
                    self.db.get_upload_cooldown_remaining() > 0 or
                    any(Path(row["video_path"]).is_file() for row in self.db.get_retryable_uploads())
                )):
                    self.db.update_episode(run_id, status="QUEUED_UPLOAD", video_path=str(final_mp4), package=package)
                    self.logger.info("Queued %s for the next eligible scheduled release", run_id)
                    run_succeeded = True
                    return 0

                report = self.uploader.publish_all(final_mp4, package)
                if report.quota_or_policy_halt:
                    self.db.set_halt(True, "; ".join(report.errors or ["Quota or policy limit reached"]))
                else:
                    cooldown = getattr(report, "upload_cooldown_hours", 0.0)
                    if isinstance(cooldown, (int, float)) and cooldown > 0:
                        self.db.set_upload_cooldown(
                            cooldown,
                            "; ".join(report.errors or ["YouTube daily upload limit reached"]),
                        )
                        self.db.update_episode(
                            run_id, status="QUEUED_UPLOAD", video_path=str(final_mp4), package=package,
                            instagram_url=report.instagram_url, error_message="; ".join(report.errors or []),
                        )
                        self.logger.info("YouTube limit reached. Queued %s for automatic upload", run_id)
                        run_succeeded = True
                        return 0

                if report.errors:
                    status = "PARTIAL_PUBLISHED" if (report.youtube_url or report.instagram_url) else "UPLOAD_FAILED"
                    self.db.update_episode(
                        run_id,
                        status=status,
                        video_path=str(final_mp4),
                        youtube_url=report.youtube_url,
                        instagram_url=report.instagram_url,
                        error_message="; ".join(report.errors),
                    )
                    self.notifier.send(
                        f"Pipeline {status}: {package.get('title', run_id)}",
                        "; ".join(report.errors),
                        level="error" if report.quota_or_policy_halt else "warning",
                        extra={"youtube_url": report.youtube_url, "instagram_url": report.instagram_url},
                    )
                    return 1

                self.db.update_episode(
                    run_id,
                    status="PUBLISHED",
                    video_path=str(final_mp4),
                    youtube_url=report.youtube_url,
                    instagram_url=report.instagram_url,
                )
            if (self.video_format in {"longform", "clip_long"} or package.get("format") == "16:9") and report.youtube_url:
                after_publish(self.settings, run_id, self.logger)
            upload_confirmed = not report.errors and bool(report.youtube_url or report.instagram_url)
            if self.settings.cleanup_video_after_upload and upload_confirmed:
                delete_video_file(final_mp4, self.logger)
                self.db.clear_video_path(run_id)
                cleanup_published_videos(
                    db=self.db,
                    output_dir=self.settings.output_dir,
                    tmp_dir=self.settings.tmp_dir,
                    logger=self.logger,
                )
            self.notifier.send(
                f"Published: {package.get('title', run_id)}",
                f"Topic: {package.get('topic', '')}",
                level="info",
                extra={"youtube_url": report.youtube_url, "instagram_url": report.instagram_url},
            )
            run_succeeded = True
            self.logger.info("=== Pipeline run_id=%s completed successfully ===", run_id)
            return 0
        except Exception as exc:
            self.logger.exception("Pipeline run_id=%s failed: %s", run_id, exc)
            self.db.update_episode(run_id, status="FAILED", error_message=str(exc))
            self.notifier.send(f"Pipeline FAILED ({run_id})", str(exc), level="error")
            return 1
        finally:
            if run_succeeded:
                self._cleanup_workdir(work_dir)


def run_daemon(runner: PipelineRunner, schedule_time: str, runs_per_day: int = 30) -> None:
    """Run the pipeline either once per day at HH:MM or evenly spaced N times per day."""
    stop_requested = False

    def _handle_signal(signum: int, _frame: Any) -> None:
        nonlocal stop_requested
        runner.logger.info("Received signal %d; shutting down daemon gracefully.", signum)
        stop_requested = True

    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)

    if runs_per_day > 1:
        interval_min = max(1, 1440 // runs_per_day)
        next_run = datetime.now()
        runner.logger.info("Daemon started: running %dx/day (every %d minutes).", runs_per_day, interval_min)
        while not stop_requested:
            if datetime.now() >= next_run:
                runner.run_once()
                next_run = datetime.now() + timedelta(minutes=interval_min)
            time.sleep(15)
        return

    target = datetime.strptime(schedule_time, "%H:%M").time()
    last = None
    runner.logger.info("Daily run scheduled at %s local time.", schedule_time)
    while not stop_requested:
        now = datetime.now()
        if now.time().replace(second=0, microsecond=0) == target and last != now.date():
            last = now.date()
            runner.run_once()
        time.sleep(15)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Autonomous Local AI Video Pipeline (auto-vid-gen)")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--run-once", action="store_true", help="Execute one full pipeline run and exit.")
    mode.add_argument("--daemon", action="store_true", help="Run continuously and trigger daily at SCHEDULE_TIME.")
    mode.add_argument("--check", action="store_true", help="Run preflight environment diagnostics and exit.")
    mode.add_argument("--serve", action="store_true", help="Start local web control center on http://127.0.0.1:8787.")
    mode.add_argument("--clear-halt", action="store_true", help="Clear manual-review circuit breaker in history.db.")
    mode.add_argument("--catchup", action="store_true", help="Complete missed uploads and missed daily cycles, then exit.")
    mode.add_argument("--replay-pending", action="store_true", help="Upload locally saved UPLOAD_FAILED videos and clean storage.")
    parser.add_argument("--skip-upload", action="store_true", help="Render MP4 locally without uploading.")
    parser.add_argument(
        "--format",
        choices=("short", "longform", "clip_short", "clip_long"),
        default="short",
        help="Video format: 9:16 short, 16:9 documentary, or claim-free clip_short/clip_long.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    settings = get_settings()
    logger = setup_logger(settings.logs_dir)

    if args.check:
        summary = summarize_preflight(run_preflight(settings))
        print(json.dumps(summary, indent=2))
        return 0 if summary["ready_for_pipeline"] else 1

    if args.clear_halt:
        db = HistoryDB(settings.db_path)
        db.set_halt(False, "Cleared via CLI")
        logger.info("Cleared manual-review halt flag.")
        return 0

    if args.serve:
        start_dashboard_server(settings, lambda: PipelineRunner(settings=settings, skip_upload=True))
        return 0

    if args.catchup:
        return run_startup_catchup(
            settings=settings,
            logger=logger,
            runner_factory=PipelineRunner,
            skip_upload=args.skip_upload,
        )

    if args.replay_pending:
        runner = PipelineRunner(settings=settings, skip_upload=args.skip_upload, video_format="short")
        retry_missed_uploads(runner)
        return 0

    runner = PipelineRunner(settings=settings, skip_upload=args.skip_upload, video_format=args.format)
    if args.daemon:
        run_daemon(runner, settings.schedule_time, settings.runs_per_day)
        return 0
    return runner.run_once()


if __name__ == "__main__":
    sys.exit(main())
