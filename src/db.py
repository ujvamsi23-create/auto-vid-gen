"""SQLite persistence for topic deduplication and pipeline run history."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, Iterator


def normalize_topic(text: str) -> str:
    """Normalize topic string for deterministic fingerprinting."""
    cleaned = "".join(ch.lower() if ch.isalnum() or ch.isspace() else " " for ch in text)
    return " ".join(cleaned.split())


def compute_topic_hash(topic: str) -> str:
    """Return SHA-256 hex digest of the normalized topic."""
    return hashlib.sha256(normalize_topic(topic).encode("utf-8")).hexdigest()


class HistoryDB:
    """Manages SQLite topic deduplication, run status, and publish logs."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path, timeout=30.0)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS episodes (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    run_id TEXT UNIQUE NOT NULL,
                    topic TEXT NOT NULL,
                    topic_hash TEXT UNIQUE NOT NULL,
                    title TEXT NOT NULL,
                    script_json TEXT NOT NULL,
                    video_path TEXT,
                    youtube_url TEXT,
                    instagram_url TEXT,
                    status TEXT NOT NULL,
                    error_message TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS pipeline_state (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )

    def get_recent_topics(self, limit: int = 100) -> list[str]:
        """Return recent topics to guide LLM prompt novelty and similarity checks."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT topic FROM episodes ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [row["topic"] for row in rows]

    def is_duplicate_topic(self, topic: str, similarity_threshold: float = 0.78) -> bool:
        """Check exact hash match and fuzzy similarity against past topics."""
        topic_hash = compute_topic_hash(topic)
        norm_candidate = normalize_topic(topic)

        with self._connect() as conn:
            exact = conn.execute(
                "SELECT 1 FROM episodes WHERE topic_hash = ? LIMIT 1",
                (topic_hash,),
            ).fetchone()
            if exact is not None:
                return True

            recent_rows = conn.execute(
                "SELECT topic FROM episodes ORDER BY id DESC LIMIT 200"
            ).fetchall()

        for row in recent_rows:
            ratio = SequenceMatcher(None, norm_candidate, normalize_topic(row["topic"])).ratio()
            if ratio >= similarity_threshold:
                return True
        return False

    def reserve_episode(self, run_id: str, package: dict[str, Any]) -> None:
        """Insert an episode record in IN_PROGRESS state after deduplication passes."""
        now = datetime.now(timezone.utc).isoformat()
        topic = package["topic"]
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO episodes (
                    run_id, topic, topic_hash, title, script_json,
                    status, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    topic,
                    compute_topic_hash(topic),
                    package["title"],
                    json.dumps(package, ensure_ascii=False),
                    "IN_PROGRESS",
                    now,
                    now,
                ),
            )

    def update_episode(
        self,
        run_id: str,
        *,
        status: str,
        video_path: str | None = None,
        youtube_url: str | None = None,
        instagram_url: str | None = None,
        error_message: str | None = None,
    ) -> None:
        """Update execution status, media paths, or published URLs for a run."""
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE episodes
                SET status = ?,
                    video_path = COALESCE(?, video_path),
                    youtube_url = COALESCE(?, youtube_url),
                    instagram_url = COALESCE(?, instagram_url),
                    error_message = ?,
                    updated_at = ?
                WHERE run_id = ?
                """,
                (status, video_path, youtube_url, instagram_url, error_message, now, run_id),
            )

    def get_published_videos_on_disk(self) -> list[tuple[str, str]]:
        """Return (run_id, video_path) pairs for videos already published to YouTube."""
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT run_id, COALESCE(video_path, '') AS video_path
                FROM episodes
                WHERE status = 'PUBLISHED'
                  AND COALESCE(youtube_url, '') != ''
                  AND COALESCE(video_path, '') != ''
                ORDER BY id ASC
                """
            ).fetchall()
        return [(row["run_id"], row["video_path"]) for row in rows]

    def clear_video_path(self, run_id: str) -> None:
        """Clear local video_path once the uploaded MP4 has been removed from disk."""
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                "UPDATE episodes SET video_path = NULL, updated_at = ? WHERE run_id = ?",
                (now, run_id),
            )

    def get_retryable_uploads(self) -> list[dict[str, Any]]:
        """Return failed/local rendered episodes safe to retry uploading to YouTube."""
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT run_id, status, video_path, script_json, COALESCE(error_message, '') AS error_message
                FROM episodes
                WHERE status IN ('UPLOAD_FAILED', 'PARTIAL_PUBLISHED', 'RENDERED_LOCAL')
                  AND COALESCE(video_path, '') != ''
                  AND COALESCE(error_message, '') NOT LIKE '%Verify publication manually%'
                ORDER BY id ASC
                """
            ).fetchall()
        results: list[dict[str, Any]] = []
        for row in rows:
            try:
                package = json.loads(row["script_json"])
            except Exception:
                continue
            results.append(
                {
                    "run_id": row["run_id"],
                    "status": row["status"],
                    "video_path": row["video_path"],
                    "package": package,
                }
            )
        return results

    def expire_stale_in_progress(self, max_age_hours: float = 3.0) -> int:
        """Mark crashed/abandoned IN_PROGRESS rows older than max_age_hours as INTERRUPTED."""
        cutoff = (datetime.now(timezone.utc) - timedelta(hours=max_age_hours)).isoformat()
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            cur = conn.execute(
                """
                UPDATE episodes
                SET status = 'INTERRUPTED',
                    error_message = COALESCE(error_message, 'Previous run interrupted before completion'),
                    updated_at = ?
                WHERE status = 'IN_PROGRESS' AND updated_at < ?
                """,
                (now, cutoff),
            )
        return int(cur.rowcount or 0)

    def get_recent_published_counts_24h(self) -> tuple[int, int]:
        """Return (short_published_24h, longform_published_24h) counts from the last 24 hours."""
        cutoff = (datetime.now(timezone.utc) - timedelta(hours=24)).isoformat()
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT script_json
                FROM episodes
                WHERE status = 'PUBLISHED'
                  AND COALESCE(youtube_url, '') != ''
                  AND created_at >= ?
                """,
                (cutoff,),
            ).fetchall()
        shorts = 0
        longforms = 0
        for row in rows:
            try:
                pkg = json.loads(row["script_json"])
            except Exception:
                shorts += 1
                continue
            is_long = pkg.get("format") == "16:9" or bool(pkg.get("chapters"))
            if is_long:
                longforms += 1
            else:
                shorts += 1
        return shorts, longforms

    def is_halted(self) -> bool:
        """Return True if pipeline was halted for manual intervention."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT value FROM pipeline_state WHERE key = 'halted_for_manual_review'"
            ).fetchone()
        return row is not None and row["value"] == "true"

    def set_halt(self, halted: bool, reason: str = "") -> None:
        """Set or clear the persistent manual-review circuit breaker."""
        now = datetime.now(timezone.utc).isoformat()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO pipeline_state (key, value, updated_at)
                VALUES ('halted_for_manual_review', ?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
                """,
                ("true" if halted else "false", now),
            )
            conn.execute(
                """
                INSERT INTO pipeline_state (key, value, updated_at)
                VALUES ('halt_reason', ?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
                """,
                (reason, now),
            )
