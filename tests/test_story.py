import json
import logging
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from src.config import Settings
from src.db import HistoryDB
from src.script_gen import ScriptGenerator, _validate_package, _validate_starlight_claims, _example


def sample():
    return dict(
        topic="binary counters", title="How high can you count?", description="A test",
        hashtags=["#computing"], character_anchor="Blue counter",
        narration="[EXAMPLE] " + " ".join(f"word{i}" for i in range(110)),
        scenes=[dict(scene_number=i, duration_seconds=6, visual_prompt=f"Example {i}", motion_hint="pan")
                for i in range(1, 11)],
    )


class TestStory(unittest.TestCase):
    def test_starlight_claims(self):
        pkg = dict(sample(), topic="Supernova light travel time")
        for field, claim in [
            ("topic", "A star's light arrives years before the event happens."),
            ("title", "Light Arrives Before The Star Dies"),
            ("description", "The shock wave travels at the speed of light."),
            ("narration", "If that star exploded five thousand years ago, the shockwave hits Earth today."),
        ]:
            with self.subTest(field=field), self.assertRaises(ValueError):
                _validate_starlight_claims({**pkg, field: claim})
        _validate_starlight_claims(dict(pkg, narration="The light reaches Earth today. The shock wave is slower."))
        _validate_starlight_claims(dict(sample(), topic="Solar wind", narration="A shock wave hits Earth today."))

    def test_inaccurate_short_regenerates_before_reservation(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = HistoryDB(Path(tmp) / "history.db")
            settings = Settings(niche="rotating", channel_genres="cosmos", scene_count=10,
                                target_duration_sec=60, rss_feed_urls="")
            gen = ScriptGenerator(settings, db, logging.getLogger(__name__))
            bad = dict(sample(), topic="Supernova", narration="The shockwave hits Earth today. " + sample()["narration"])
            good = dict(sample(), topic="The Crab Nebula", narration="The light arrives first. " + sample()["narration"])
            with patch.object(gen, "_call_ollama", side_effect=[json.dumps(bad), json.dumps(good)]) as generate:
                self.assertEqual(gen.generate_unique_package("retry")["topic"], good["topic"])
            self.assertIn("shock wave moves much more slowly", generate.call_args.args[0])
            self.assertEqual(db.get_recent_topics(), [good["topic"]])

    def test_validation(self):
        _validate_package(sample(), 10)
        for key, value in [("duration_seconds", float("nan")), ("duration_seconds", 4),
                           ("scene_number", 2), ("visual_prompt", "Example 3"), ("motion_hint", "")]:
            package = sample()
            package["scenes"][0][key] = value
            with self.assertRaises(ValueError):
                _validate_package(package, 10)

    def test_repeated_safety_rejection_changes_prompt_without_bypassing_filter(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = HistoryDB(Path(tmp) / "history.db")
            settings = Settings(niche="rotating", channel_genres="cosmos,future-tech", scene_count=10,
                                target_duration_sec=60, rss_feed_urls="")
            gen = ScriptGenerator(settings, db, logging.getLogger(__name__))
            rejected = json.dumps(dict(sample(), topic="A stellar explosion"))
            with patch.object(gen.seed_ingestor, "fetch_inspiration_seeds", return_value=["Example headline"]), \
                    patch.object(gen, "_call_ollama", side_effect=[rejected, rejected, json.dumps(sample())]) as generate:
                result = gen.generate_unique_package("new-premise")
            first, second, third = [call.args[0] for call in generate.call_args_list]
            self.assertIn("Example headline", first)
            self.assertNotIn("Example headline", second + third)
            self.assertIn("lunar phases", second)
            self.assertEqual(result["genre"], "future-tech")
            self.assertEqual(db.get_recent_topics(), [sample()["topic"]])

    @patch("src.ollama_client.requests.post")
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
