"""Lightweight standalone process that deletes already-published local videos to reclaim disk space."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.config import get_settings
from src.catchup import acquire_pipeline_lock
from src.db import HistoryDB
from src.logger import setup_logger
from src.storage_cleaner import cleanup_published_videos


def main() -> int:
    """Reclaim local storage for videos already published to YouTube."""
    settings = get_settings()
    logger = setup_logger(settings.logs_dir)
    if not settings.cleanup_video_after_upload:
        logger.info("Post-upload video cleanup is disabled (CLEANUP_VIDEO_AFTER_UPLOAD=false).")
        return 0
    # A sleeping machine can make an active render appear older than the stale
    # threshold. The running pipeline already cleans up after publication.
    try:
        with acquire_pipeline_lock(settings.data_dir / "pipeline.lock", wait_sec=0):
            stats = cleanup_published_videos(
                db=HistoryDB(settings.db_path),
                output_dir=settings.output_dir,
                tmp_dir=settings.tmp_dir,
                logger=logger,
            )
    except TimeoutError:
        logger.info("Deferred scheduled cleanup while a pipeline job is running.")
        return 0
    logger.info(
        "Storage cleanup complete: deleted %d uploaded video(s), %d stale temp dir(s), freed %.2f MB.",
        stats.deleted_videos,
        stats.deleted_temp_dirs,
        stats.bytes_freed / (1024 * 1024),
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
