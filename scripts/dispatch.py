"""Check releases separately from rendering, on logon, wake and periodic recovery."""
import logging
from logging.handlers import RotatingFileHandler
from types import SimpleNamespace
import time

from scripts.continuous import readiness
from src.catchup import acquire_pipeline_lock, retry_missed_uploads
from src.config import get_settings
from src.db import HistoryDB
from src.thumbnails import ThumbnailQueue, generate_open_source_thumbnail
from src.uploader import Uploader


def check_releases(settings, db, log):
    reason = readiness(settings, db, upload_only=True)
    if reason:
        log.info("Release check deferred (%s)", reason)
        return
    pending = db.get_retryable_uploads()
    delay = db.get_upload_cooldown_remaining()
    log.info("Release check: %d pending, %.0fs remaining", len(pending), delay)
    if pending and delay <= 0:
        runner = SimpleNamespace(skip_upload=False, settings=settings, db=db, logger=log,
                                 uploader=Uploader(settings, log))
        retry_missed_uploads(runner)
    queue = ThumbnailQueue(settings)
    # Retry artwork even when the video queue is empty. Keep API denials isolated.
    if not queue.blocked() and not db.is_halted():
        for job in queue.jobs():
            if not (job["video"] and job["artwork"]):
                continue
            try:
                log.info("%s", queue.apply(job["video"]))
            except Exception as exc:
                log.warning("Cover deferred for %s (%s)", job["video"], type(exc).__name__)
                if queue.blocked():
                    break
    for job in queue.jobs():
        if not job["artwork"] and job["video"]:
            attempt = queue.root / "attempts" / job["run"]
            if attempt.exists() and time.time() - attempt.stat().st_mtime < 1800:
                continue
            attempt.parent.mkdir(parents=True, exist_ok=True)
            attempt.touch()
            generate_open_source_thumbnail(settings, job, log)
            break


def main():
    settings = get_settings()
    log = logging.getLogger("release")
    handler = RotatingFileHandler(settings.logs_dir / "release.log", maxBytes=500000, backupCount=3)
    handler.setFormatter(logging.Formatter("%(asctime)s %(message)s"))
    log.addHandler(handler)
    log.setLevel(logging.INFO)
    try:
        with acquire_pipeline_lock(settings.data_dir / "dispatch.lock", wait_sec=0):
            check_releases(settings, HistoryDB(settings.db_path), log)
    except Exception as exc:
        log.warning("Release check deferred (%s). Next check will retry.", type(exc).__name__)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
