"""Offline checks for the same quality decisions used by the background worker."""
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from PIL import Image

from src.film import Shot, camera, photo_timeline
from src.media_utils import TimedBeat, synthesize_continuous_speech
from src.music_gen import prepare_background_music
from src.photography import nasa_photos, relevant_photo, save_hd_photo
from src.render_guardrails import full_hd, validate_pre_render_package
from src.script_gen import ScriptGenerator, _validate_lunar_claims


class ProductionQuality(unittest.TestCase):
    def test_no_desktop_speech_or_stale_audio_after_neural_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "voice.wav.mp3").write_bytes(b"x" * 2048)
            with patch("src.media_utils._edge_stream_with_boundaries", new_callable=AsyncMock,
                       side_effect=[TimeoutError(), ConnectionError(), []]) as speech, \
                    patch("src.media_utils.time.sleep"), patch("src.media_utils.subprocess.run") as run:
                with self.assertRaisesRegex(RuntimeError, "Neural narration unavailable"):
                    synthesize_continuous_speech(full_text="A test.", root=root, ffmpeg="ffmpeg",
                                                 voice="Neural", rate="-4%", fps=30, words_per_beat=4)
                self.assertEqual(speech.await_count, 3)
                run.assert_not_called()
                self.assertFalse((root / "voice.wav.mp3").exists())

    def test_missing_music_does_not_synthesize_tones(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict("os.environ", BGM_PATH=""):
            with self.assertRaises(FileNotFoundError):
                prepare_background_music(3, "cosmos", Path(tmp), "ffmpeg", Path(tmp))

    def test_dimensions_require_both_edges_and_original_pixels(self):
        self.assertTrue(full_hd(1920, 1080))
        self.assertTrue(full_hd(1080, 1920))
        self.assertFalse(full_hd(4096, 900))
        self.assertFalse(full_hd(1200, 1200))
        with self.assertRaisesRegex(ValueError, "dimensions"):
            validate_pre_render_package({"title": "A", "narration": "word " * 12}, 1280, 720)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "photo.jpg"
            buf = io.BytesIO()
            Image.new("RGB", (960, 540)).save(buf, format="JPEG")
            response = MagicMock()
            response.__enter__.return_value.iter_content.return_value = [buf.getvalue()]
            with patch("src.photography.requests.get", return_value=response):
                self.assertFalse(save_hd_photo("https://upload.wikimedia.org/image.jpg", path))
                self.assertFalse(path.exists())
            path.write_bytes(buf.getvalue())
            with self.assertRaisesRegex(ValueError, "sub-HD"):
                next(camera(Shot(0, path, (.5,.6)), 3))

    def test_original_nasa_assets_and_subject_matching(self):
        self.assertFalse(relevant_photo("Moon craters", "Craters of the Moon, Idaho"))
        response = MagicMock()
        response.json.return_value = {"collection": {"items": [
            {"data": [{"nasa_id": "Apollo_11", "title": "Craters on the Moon"}],
             "links": [{"href": "thumbnail.jpg"}]}
        ]}}
        with patch("src.photography.requests.get", return_value=response), \
                patch("src.photography.save_hd_photo", return_value=True) as save:
            photos = nasa_photos("Moon craters", Path("."), 4, vertical=True)
            self.assertEqual(len(photos), 1)
            self.assertTrue(save.call_args.args[0].endswith("/Apollo_11~orig.jpg"))
            self.assertTrue(save.call_args.kwargs["vertical"])

    def test_cut_points_follow_narration(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = [Path(tmp) / f"{i}.jpg" for i in range(4)]
            for path in paths:
                Image.new("RGB", (1280, 2160)).save(path)
            beats = [TimedBeat("Following the outer crater rim", i, i+2, 60) for i in range(0, 20, 2)]
            shots, lines = photo_timeline(paths, beats, 20)
            self.assertEqual([s.source for s in shots], paths)
            self.assertTrue(all(s.start in {b.start_sec for b in beats} for s in shots))
            self.assertIn("|", lines[0][1])
            self.assertEqual(next(camera(shots[0], 2)).shape, (1920,1080,3))

    def test_script_structure_and_recurring_claims(self):
        item = {"narration": ["Look up", "Which crater came first?"]}
        ScriptGenerator._normalize_package(item, 8, 50)
        self.assertEqual(item["narration"], "Look up. Which crater came first?")
        for invalid in (["Hi.", "Hi."], ["[camera pans]"], ["Narrator: hello"]):
            with self.assertRaises(ValueError):
                ScriptGenerator._normalize_package({"narration": invalid}, 8, 50)
        pkg = dict(topic="Lunar craters", title="Craters", description="Moon")
        with self.assertRaises(ValueError):
            _validate_lunar_claims(dict(pkg, narration="Asteroids hit the Moon's surface gently."))
        _validate_lunar_claims(dict(pkg, narration="New impacts can erase older craters."))
