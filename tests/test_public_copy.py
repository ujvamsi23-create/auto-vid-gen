"""Regression checks for model-generated production notes and link-free publishing."""
import logging
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from src.config import Settings
from src.public_copy import clean_description, has_production_text, publication_issue
from src.render_guardrails import editorial_issue, validate_pre_render_package
from src.safety_filter import SafetyPolicyError, validate_package_safety
from src.uploader import Uploader


class PublicCopy(unittest.TestCase):
    def test_metadata_in_spoken_or_visible_fields_never_passes(self):
        intro = "Watch the sunlight bounce back towards the camera as we pass over the sea."
        for extra in (
            {"narration": intro + " End of commentary. duration_seconds 60 credit_line NASA"},
            {"narration": intro + " background_music_url https://example.com/ocean_dance.mp3"},
            {"narration": intro + " Video link in the description."},
            {"narration": intro + " thumbnail_image_url"},
            {"narration": intro + " #SunGlitter #EarthViews"},
            {"chapters": [{"narration": "Visit example.org/watch"}]},
            {"chapters": [{"on_screen_bullets": ["www.example.com"]}]},
            {"dialogue": [{"speaker": "NOVA", "line": "Background music URL below."}]},
            {"scenes": [{"caption": "video_id VD1234"}]},
            {"chapter_timestamps": ["00:00 Music: ending.wav"]},
        ):
            package = {"title": "Sunlight", "narration": intro, **extra}
            with self.subTest(extra=extra):
                with self.assertRaises(SafetyPolicyError):
                    validate_package_safety(package)
                with self.assertRaises(ValueError):
                    validate_pre_render_package(package, 1920, 1080)
                self.assertTrue(editorial_issue(package))
                with self.assertRaisesRegex(ValueError, "metadata"):
                    Uploader(Settings(), logging.getLogger()).upload_youtube_short(Path("unused"), package)

    def test_keep_real_dialogue_and_private_evidence(self):
        self.assertFalse(has_production_text("How much space does an audio file take?"))
        self.assertFalse(has_production_text("Flight duration: nine days."))
        self.assertFalse(publication_issue({"narration": "Why does music sound different?",
                                            "source_url": "https://nasa.gov/",
                                            "media_sources": ["https://example.org/art"]}))
        self.assertTrue(publication_issue({"description": "Archive photo (CC BY 4.0) https://example.org"}))
        self.assertEqual(clean_description("Intro.\n\nClaim-free video sources:\nhttps://example.com"), "Intro.")
        self.assertEqual(clean_description("A story.\n\nMusic: track.mp3\nThumbnail: art.jpg"), "A story.")

    def test_youtube_request_has_no_source_links_but_preserves_chapters(self):
        pkg = {"title": "Sunlight", "narration": "Watch the reflection.", "hashtags": ["#Light", "https://bad.org"],
               "description": "Sunlight at sea.\n\nPhotography (cropped and animated)\nNASA https://example.org",
               "source_url": "https://example.com", "chapter_timestamps": ["00:00 Reflections", "00:30 Lights"]}
        settings = Settings(youtube_client_id="test", youtube_client_secret="test", youtube_refresh_token="test",
                            monetization_cta="Free tools https://your-link-here.example.com")
        with tempfile.TemporaryDirectory() as d, patch("google.oauth2.credentials.Credentials"), \
                patch("googleapiclient.discovery.build") as build:
            path = Path(d)/"test.mp4"
            path.write_bytes(b"test")
            insert = build.return_value.videos.return_value.insert
            insert.return_value.next_chunk.return_value = (None, {"id":"fixture"})
            for fmt in ["16:9", "9:16"]:
                Uploader(settings, logging.getLogger()).upload_youtube_short(path, dict(pkg, format=fmt))
                snippet = insert.call_args.kwargs["body"]["snippet"]
                self.assertIn("Sunlight at sea.", snippet["description"])
                self.assertIn("00:30 Lights", snippet["description"])
                self.assertIn("synthetic narration", snippet["description"])
                self.assertIn("#Light", snippet["description"])
                self.assertNotIn("http", str(snippet))
                self.assertNotIn("Photography", str(snippet))
