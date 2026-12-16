"""Unit tests for core auto-vid-gen logic (runs without external GPU/API dependencies)."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from src.db import HistoryDB, compute_topic_hash, normalize_topic


class TestHistoryAndValidation(unittest.TestCase):
    """Verify topic deduplication, SQLite state persistence, and CLI helpers."""

    def test_topic_normalization_and_deduplication(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = HistoryDB(Path(tmp) / "history.db")
            package = {
                "topic": "Signal from a dead satellite orbiting Jupiter",
                "title": "The Dead Satellite Signal",
                "description": "Sci-fi micro-story",
                "hashtags": ["#shorts"],
                "character_anchor": "Astronaut in amber suit",
                "narration": "word " * 140,
                "scenes": [{"scene_number": 1, "duration_seconds": 6, "visual_prompt": "x", "motion_hint": "pan"}],
            }
            db.reserve_episode("run-001", package)

            self.assertEqual(
                compute_topic_hash("Signal from a dead satellite orbiting Jupiter!"),
                compute_topic_hash(normalize_topic("signal   from a dead satellite orbiting jupiter")),
            )
            self.assertTrue(db.is_duplicate_topic("Signal from a dead satellite orbiting Jupiter"))
            self.assertTrue(db.is_duplicate_topic("Signal from a dead satellite orbiting Jupiter moon"))
            self.assertFalse(db.is_duplicate_topic("Android hiding a dandelion inside Mars greenhouse"))

    def test_circuit_breaker_halt_toggle(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = HistoryDB(Path(tmp) / "history.db")
            self.assertFalse(db.is_halted())
            db.set_halt(True, "YouTube quotaExceeded")
            self.assertTrue(db.is_halted())
            db.set_halt(False, "Cleared")
            self.assertFalse(db.is_halted())

    def test_episode_status_updates(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = HistoryDB(Path(tmp) / "history.db")
            pkg = {
                "topic": "Unique wormhole commuter train",
                "title": "The 9-Second Window",
                "description": "Short story",
                "hashtags": ["#shorts"],
                "character_anchor": "Engineer",
                "narration": "word " * 140,
                "scenes": [{"scene_number": 1, "duration_seconds": 6, "visual_prompt": "x", "motion_hint": "pan"}],
            }
            db.reserve_episode("run-002", pkg)
            db.update_episode(
                "run-002",
                status="PUBLISHED",
                video_path="output/run-002.mp4",
                youtube_url="https://youtube.com/shorts/abc123",
            )
            recent = db.get_recent_topics(limit=5)
            self.assertEqual(recent, ["Unique wormhole commuter train"])
            self.assertIsNotNone(json.dumps(recent))


if __name__ == "__main__":
    unittest.main()
