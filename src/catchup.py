"""Startup and wake catch-up runner for missed uploads and missed daily video cycles."""

from __future__ import annotations

import logging
import socket
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

import requests

from src.config import Settings
from src.db import HistoryDB
from src.public_copy import publication_issue
from src.storage_cleaner import cleanup_published_videos, delete_video_file


@contextmanager
def acquire_pipeline_lock(lock_path: Path, logger: logging.Logger | None = None, wait_sec: int = 1800) -> Iterator[None]:
    """Serialize pipeline runs across startup catch-up and scheduled tasks via an OS file lock."""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    handle = lock_path.open("a+b")
    deadline = time.monotonic() + max(0, wait_sec)
    locked = False
    try:
        while True:
            try:
                handle.seek(0)
                if hasattr(handle, "fileno"):
                    try:
                        import msvcrt

                        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                    except ImportError:
                        import fcntl

                        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                locked = True
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise TimeoutError(f"Timed out waiting for pipeline lock: {lock_path}")
                if logger:
                    logger.info("Another pipeline run is active; waiting for lock...")
                time.sleep(min(10, max(0, deadline - time.monotonic())))
        yield
    finally:
        if locked:
            try:
                handle.seek(0)
                try:
                    import msvcrt

                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                except ImportError:
                    import fcntl

                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
        handle.close()


def wait_for_network(logger: logging.Logger, timeout_sec: int = 90) -> bool:
    """Wait after boot/wake until outbound DNS/HTTPS connectivity is ready."""
    deadline = time.monotonic() + max(1, timeout_sec)
    while time.monotonic() < deadline:
        try:
            with socket.create_connection(("www.googleapis.com", 443), timeout=4):
                return True
        except OSError:
            logger.info("Waiting for network connectivity after system startup/wake...")
            time.sleep(5)
    logger.warning("Network not reachable after %ds; continuing anyway.", timeout_sec)
    return False


def wait_for_ollama(settings: Settings, logger: logging.Logger, timeout_sec: int = 60) -> bool:
    """Wait until the local Ollama API responds on configured base URL."""
    ollama_url = settings.ollama_base_url.replace("://localhost:", "://127.0.0.1:")
    deadline = time.monotonic() + max(1, timeout_sec)
    while time.monotonic() < deadline:
        try:
            resp = requests.get(f"{ollama_url}/api/tags", timeout=10)
            resp.raise_for_status()
            return True
        except Exception:
            logger.info("Waiting for Ollama service at %s...", ollama_url)
            time.sleep(5)
    logger.warning("Ollama did not respond within %ds.", timeout_sec)
    return False


def build_catchup_formats(
    short_24h: int,
    longform_24h: int,
    short_target: int,
    longform_target: int,
    max_runs: int,
) -> list[str]:
    """Compute ordered list of missed video formats ('longform'/'short') up to max_runs."""
    long_deficit = max(0, longform_target - longform_24h)
    short_deficit = max(0, short_target - short_24h)
    plan: list[str] = []
    # Interleave missed cycles, prioritizing long-form first when deficits exist
    while len(plan) < max(0, max_runs) and (long_deficit > 0 or short_deficit > 0):
        if long_deficit > 0:
            plan.append("longform")
            long_deficit -= 1
            if len(plan) >= max_runs:
                break
        if short_deficit > 0:
            plan.append("short")
            short_deficit -= 1
    return plan


def retry_missed_uploads(runner) -> int:
    """Complete any pending/failed YouTube uploads whose MP4 still exists locally."""
    if runner.skip_upload or not runner.settings.enable_youtube_upload:
        return 0
    try:
        with acquire_pipeline_lock(getattr(runner.settings, "data_dir", runner.db.db_path.parent) / "release.lock", wait_sec=0):
            return _release_pending(runner)
    except TimeoutError:
        runner.logger.info("Another publisher is active. Recheck next cycle.")
        return 0


def _release_pending(runner) -> int:
    if runner.db.is_halted() or runner.db.get_upload_cooldown_remaining() > 0:
        return 0
    completed = 0
    for item in runner.db.get_retryable_uploads():
        if completed and runner.db.get_upload_cooldown_remaining() > 0:
            break
        run_id = item["run_id"]
        video_path = Path(item["video_path"])
        if not video_path.is_file():
            runner.logger.info("Skipping missed-upload replay for %s: file missing on disk.", run_id)
            continue
        package = item["package"]
        if publication_issue(package) and item.get("status") != "QUEUED_UPLOAD":
            # Preserve any receipt reconciliation state. Never send a suspect render.
            runner.logger.warning("Skipped replay of %s pending content review", run_id)
            continue
        if item.get("status") == "QUEUED_UPLOAD":
            from src.render_guardrails import editorial_issue
            issue = editorial_issue(package)
            if issue:
                runner.db.update_episode(run_id, status="EDITORIAL_REVIEW", error_message=issue)
                runner.logger.warning("Held %s for review (%s)", run_id, issue)
                continue
        # Older builds can leave scheduled drafts that have never passed the current review.
        # Keep failed/partial submissions on their existing receipt reconciliation path.
        if item.get("status") == "QUEUED_UPLOAD" and package.get("mode") == "clip_commentary":
            from src.clip_farmer import validate_commentary
            try:
                validate_commentary(package, package.get("format") == "16:9")
            except (ValueError, KeyError) as exc:
                runner.db.update_episode(run_id, status="EDITORIAL_REVIEW", error_message=str(exc))
                runner.logger.warning("Held queued commentary %s for review (%s)", run_id, exc)
                continue
        runner.logger.info("Retrying missed upload for %s (%s)...", run_id, package.get("title", run_id))
        report = runner.uploader.publish_all(video_path, package)
        if report.quota_or_policy_halt:
            runner.db.set_halt(True, "; ".join(report.errors or ["Quota or policy limit reached"]))
            runner.db.update_episode(
                run_id,
                status="UPLOAD_FAILED",
                error_message="; ".join(report.errors or ["Quota or policy limit reached"]),
            )
            break
        cooldown = getattr(report, "upload_cooldown_hours", 0.0)
        if isinstance(cooldown, (int, float)) and cooldown > 0:
            runner.db.set_upload_cooldown(
                cooldown,
                "; ".join(report.errors or ["YouTube daily upload limit reached"]),
            )
            runner.db.update_episode(
                run_id,
                status="QUEUED_UPLOAD",
                error_message="; ".join(report.errors or ["YouTube daily upload limit reached"]),
            )
            break
        if report.errors:
            status = "PARTIAL_PUBLISHED" if (report.youtube_url or report.instagram_url) else "UPLOAD_FAILED"
            runner.db.update_episode(
                run_id,
                status=status,
                youtube_url=report.youtube_url,
                instagram_url=report.instagram_url,
                error_message="; ".join(report.errors),
            )
            if getattr(report, "youtube_interrupted", False) is True:
                # Let the worker recheck connectivity before risking another file.
                runner.logger.warning("YouTube connection lost. Ending this replay pass at %s.", run_id)
                break
            continue
        runner.db.update_episode(
            run_id,
            status="PUBLISHED",
            youtube_url=report.youtube_url,
            instagram_url=report.instagram_url,
        )
        if (package.get("format") == "16:9" or package.get("chapters")) and report.youtube_url:
            from src.thumbnails import after_publish

            after_publish(runner.settings, run_id, runner.logger)
        if runner.settings.cleanup_video_after_upload and not report.errors and (report.youtube_url or report.instagram_url):
            delete_video_file(video_path, runner.logger)
            runner.db.clear_video_path(run_id)
        completed += 1
        runner.logger.info("Completed missed upload %s -> %s", run_id, report.youtube_url)
    return completed


def run_startup_catchup(settings: Settings, logger: logging.Logger, runner_factory, skip_upload: bool = False) -> int:
    """Wait for services after system boot/wake, finish missed uploads, and generate missed cycles."""
    with acquire_pipeline_lock(settings.data_dir / "pipeline.lock", logger=logger):
        db = HistoryDB(settings.db_path)
        if db.is_halted():
            logger.error("Catch-up aborted: pipeline is halted pending manual review (--clear-halt to resume).")
            return 2

        expired = db.expire_stale_in_progress(max_age_hours=3.0)
        if expired:
            logger.info("Marked %d stale IN_PROGRESS run(s) as INTERRUPTED.", expired)

        cleanup_published_videos(db=db, output_dir=settings.output_dir, tmp_dir=settings.tmp_dir, logger=logger)

        wait_for_network(logger, timeout_sec=90)
        wait_for_ollama(settings, logger, timeout_sec=60)

        # Phase 1: Finish any already-rendered missed uploads first
        upload_runner = runner_factory(settings=settings, skip_upload=skip_upload, video_format="short")
        retry_missed_uploads(upload_runner)
        if db.is_halted():
            logger.error("Catch-up halted after upload retry quota/policy guard.")
            return 2

        # Phase 2: Generate + render + upload missed daily cycles (even if script/video weren't started yet)
        short_24h, longform_24h = db.get_recent_published_counts_24h()
        plan = build_catchup_formats(
            short_24h=short_24h,
            longform_24h=longform_24h,
            short_target=settings.short_runs_per_day,
            longform_target=settings.longform_runs_per_day,
            max_runs=settings.catchup_max_runs_per_wake,
        )
        if not plan:
            logger.info(
                "Startup catch-up: schedule up-to-date (last 24h: %d/%d shorts, %d/%d longform).",
                short_24h,
                settings.short_runs_per_day,
                longform_24h,
                settings.longform_runs_per_day,
            )
            return 0

        logger.info(
            "Startup catch-up running %d missed cycle(s): %s (last 24h: %d/%d shorts, %d/%d longform).",
            len(plan),
            ", ".join(plan),
            short_24h,
            settings.short_runs_per_day,
            longform_24h,
            settings.longform_runs_per_day,
        )
        max_queued = int(getattr(settings, "max_queued_videos", 6) or 0)
        publishing_enabled = settings.enable_youtube_upload or settings.enable_instagram_upload
        if not skip_upload and publishing_enabled and max_queued > 0:
            queued_count = db.count_queued_unuploaded_videos()
            if queued_count >= max_queued:
                logger.info(
                    "Startup catch-up skipped new generation: upload queue full (%d/%d un-uploaded videos).",
                    queued_count,
                    max_queued,
                )
                cleanup_published_videos(db=db, output_dir=settings.output_dir, tmp_dir=settings.tmp_dir, logger=logger)
                return 0

        overall_rc = 0
        for idx, fmt in enumerate(plan, start=1):
            if db.is_halted():
                logger.error("Stopping catch-up at item %d/%d due to manual-review halt.", idx, len(plan))
                overall_rc = 2
                break
            if not skip_upload and publishing_enabled and max_queued > 0:
                queued_count = db.count_queued_unuploaded_videos()
                if queued_count >= max_queued:
                    logger.info(
                        "Stopping catch-up at item %d/%d: upload queue reached %d/%d un-uploaded videos.",
                        idx,
                        len(plan),
                        queued_count,
                        max_queued,
                    )
                    break
            runner = runner_factory(settings=settings, skip_upload=skip_upload, video_format=fmt)
            rc = runner._execute_once()
            if rc != 0:
                overall_rc = rc
                if db.is_halted():
                    break

        cleanup_published_videos(db=db, output_dir=settings.output_dir, tmp_dir=settings.tmp_dir, logger=logger)
        return overall_rc
