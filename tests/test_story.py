import json
import logging
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from src.config import Settings
from src.db import HistoryDB
from src.script_gen import ScriptGenerator, _validate_package, _example


def sample():
    return dict(
        topic="binary counters", title="How high can you count?", description="A test",
        hashtags=["#computing"], character_anchor="Blue counter",
        narration="[EXAMPLE] " + " ".join(f"word{i}" for i in range(110)),
        scenes=[dict(scene_number=i, duration_seconds=6, visual_prompt=f"Example {i}", motion_hint="pan")
                for i in range(1, 11)],
    )


class TestStory(unittest.TestCase):
    def test_validation(self):
        _validate_package(sample(), 10)
        for key, value in [("duration_seconds", float("nan")), ("duration_seconds", 4),
                           ("scene_number", 2), ("visual_prompt", "Example 3"), ("motion_hint", "")]:
            package = sample()
            package["scenes"][0][key] = value
            with self.assertRaises(ValueError):
                _validate_package(package, 10)

    @patch("src.script_gen.requests.post")
    def test_example_and_reuse(self, post):
        with tempfile.TemporaryDirectory() as tmp:
            db = HistoryDB(Path(tmp) / "history.db")
            settings = Settings(niche="computer engineering", language="English", scene_count=10,
                                target_duration_sec=60, ollama_model="qwen3.5:4b")
            gen = ScriptGenerator(settings, db, logging.getLogger(__name__))
            package = sample()
            post.return_value.json.return_value = {"response": json.dumps(package)}
            result = gen.generate_unique_package("first")
            self.assertIn(_example(0), result["narration"])
            self.assertFalse(post.call_args.kwargs["json"]["think"])
            package["topic"] = "camera sensors"
            post.return_value.json.return_value = {"response": json.dumps(package)}
            with self.assertRaises(RuntimeError):
                gen.generate_unique_package("second", max_attempts=1)
            self.assertEqual(db.get_recent_topics(), ["binary counters"])
