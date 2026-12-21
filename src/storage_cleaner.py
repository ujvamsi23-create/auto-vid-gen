"""Automatic post-upload video deletion and disk-space reclamation utilities."""

from __future__ import annotations

import logging
import re
import shutil
import time
from dataclasses import dataclass
from pathlib import Path

from src.db import HistoryDB


_UUID_DIR_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.IGNORECASE)


@dataclass(frozen=True)
class CleanupStats:
    """Summary of files removed and bytes reclaimed by storage cleanup."""

    deleted_videos: int = 0
    deleted_temp_dirs: int = 0
    bytes_freed: int = 0


def delete_video_file(video_path: Path, logger: logging.Logger | None = None) -> int:
    """Delete a local rendered video file if it exists and return bytes freed."""
    target = Path(video_path)
    if not target.is_file():
        return 0
    size = target.stat().st_size
    target.unlink(missing_ok=True)
    if logger:
        logger.info("Deleted local uploaded video %s (freed %.2f MB)", target.name, size / (1024 * 1024))
    return size


def cleanup_published_videos(
    db: HistoryDB,
    output_dir: Path,
    tmp_dir: Path,
    logger: logging.Logger | None = None,
    stale_tmp_hours: float = 6.0,
) -> CleanupStats:
    """Delete all locally cached MP4s already marked PUBLISHED on YouTube and stale UUID temp dirs."""
    deleted_videos = 0
    deleted_temp_dirs = 0
    bytes_freed = 0

    output_resolved = output_dir.resolve()
    for run_id, raw_path in db.get_published_videos_on_disk():
        candidates: list[Path] = []
        if raw_path:
            p = Path(raw_path)
            if p.resolve().parent == output_resolved:
                candidates.append(p)
        fallback = output_dir / f"{run_id}.mp4"
        if fallback not in candidates:
            candidates.append(fallback)

        removed_any = False
        for candidate in candidates:
            freed = delete_video_file(candidate, logger=logger)
            if freed > 0:
                bytes_freed += freed
                deleted_videos += 1
                removed_any = True
        if not removed_any and all(not c.exists() for c in candidates):
            # Keep DB tidy when files were already removed
            db.clear_video_path(run_id)
        elif removed_any:
            db.clear_video_path(run_id)

    # Also reclaim any stale UUID render workspaces left behind by interrupted runs
    if tmp_dir.is_dir():
        cutoff = time.time() - max(0.0, stale_tmp_hours) * 3600.0
        for entry in tmp_dir.iterdir():
            if not entry.is_dir() or not _UUID_DIR_RE.match(entry.name):
                continue
            try:
                if entry.stat().st_mtime > cutoff:
                    continue
                dir_bytes = sum(f.stat().st_size for f in entry.rglob("*") if f.is_file())
                shutil.rmtree(entry, ignore_errors=True)
                deleted_temp_dirs += 1
                bytes_freed += dir_bytes
                if logger:
                    logger.info("Removed stale temp workspace %s (freed %.2f MB)", entry.name, dir_bytes / (1024 * 1024))
            except OSError:
                continue

    return CleanupStats(
        deleted_videos=deleted_videos,
        deleted_temp_dirs=deleted_temp_dirs,
        bytes_freed=bytes_freed,
    )
