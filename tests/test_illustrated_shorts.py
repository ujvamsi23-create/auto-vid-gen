"""Offline release tests. Never access the production channel."""

from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import MagicMock, patch

import numpy as np

from src import illustrated_shorts as art
from src.media_utils import TimedBeat


class IllustrationTests(TestCase):
    def setUp(self):
        self.story = {
            "subject": "lighthouse",
            "title": "The lighthouse",
            "format": "9:16",
            "visual_review": art.MISSING,
            "scenes": [{}],
        }
        self.beats = [TimedBeat("Light", 0, 4, 120, (("Light", 0.1, 3.9),))]

    def test_scope(self):
        self.assertEqual(art.theme_for(self.story), "beacon")
        for change in (
            {"mode": "original_comedy"},
            {"mode": "creator_commentary"},
            {"is_clip_farm": True},
            {"visual_review": "Manual hold"},
            {"format": "16:9"},
        ):
            self.assertIsNone(art.theme_for(dict(self.story, **change)))
        other = dict(self.story, subject="Glass", title="Inside a lens", narration="imagine a lighthouse")
        self.assertEqual(art.theme_for(other), "type")
        self.assertIsNone(art.theme_for(dict(other, scenes=[])))

    def test_missing_photos_and_provider_errors_use_the_illustrated_master(self):
        from src.preview import render

        package = dict(self.story, narration="A distant light", genre="mystery")
        package.pop("visual_review")

        def finish(story, beats, seconds, voice, output, ffmpeg, **kwargs):
            output.write_bytes(b"finished")
            return True

        with (
            TemporaryDirectory() as td,
            patch.dict("os.environ", ENABLE_CLIP_FARM="true"),
            patch("src.preview.validate_pre_render_package"),
            patch("src.preview.synthesize_continuous_speech", return_value=("voice", self.beats, 4)),
            patch("src.preview.review_short_audio", create=True),
            patch("src.preview.prepare_background_music", return_value=None),
            patch("src.film.try_photo_story", side_effect=TimeoutError),
            patch("src.clip_farmer.fetch_claim_free_clips", side_effect=ConnectionError),
            patch.object(art, "render_illustration", side_effect=finish) as illustrator,
        ):
            self.assertEqual(render(package, Path(td) / "master.mp4").read_bytes(), b"finished")
            illustrator.assert_called_once()
            self.assertNotIn("visual_review", package)

    def test_each_scene_moves_at_full_hd(self):
        for theme in art._THEMES:
            with self.subTest(theme=theme):
                a = art.backdrop(theme)
                b = a.copy()
                self.assertEqual(a.shape, (1920, 1080, 3))
                for frame, t in [(a, 0.0), (b, 0.9)]:
                    if theme in {"sea", "beacon"}:
                        art.ocean(frame, t, 0, theme == "beacon")
                    else:
                        art.diagram(frame, t, 0, theme)
                self.assertGreater(np.count_nonzero(a != b), 2000)

    def test_timed_type_uses_spoken_words(self):
        bg = art.backdrop("type")
        beat = TimedBeat("Sea light", 0, 2, 60, (("Sea", 0, 0.7), ("light", 0.8, 1.5)))
        self.assertFalse(np.array_equal(art.type_panel(bg, beat, 0), art.type_panel(bg, beat, 1)))

    def test_preexisting_review_and_missing_timings_are_not_released(self):
        for change, beats in [
            ({"visual_review": "manual review"}, self.beats),
            ({}, [TimedBeat("Light", 0, 4, 120)]),
        ]:
            p = dict(self.story, **change)
            with patch.object(art, "validate_pre_render_package"):
                self.assertFalse(art.render_illustration(p, beats, 4, "audio", "video", "ffmpeg"))
            self.assertTrue(p["visual_review"])

    def test_release_only_after_completed_audit(self):
        with (
            TemporaryDirectory() as td,
            patch.object(art, "validate_pre_render_package"),
            patch.object(art.subprocess, "Popen") as popen,
            patch.object(art, "audit_rendered_video") as audit,
            patch.object(art, "FPS", 1),
        ):
            out = Path(td) / "out.mp4"
            out.write_bytes(b"previous master")
            proc = MagicMock()
            proc.wait.return_value = 0
            proc.stdin.write = lambda buffer: len(buffer)
            popen.return_value.__enter__.return_value = proc
            audit.side_effect = RuntimeError("review failed")
            with self.assertRaisesRegex(RuntimeError, "review failed"):
                art.render_illustration(self.story, self.beats, 4, "audio", out, "ffmpeg")
            self.assertEqual(out.read_bytes(), b"previous master")
            self.assertEqual(self.story["visual_review"], art.MISSING)
            audit.side_effect = lambda p, *args, **kw: p.write_bytes(b"verified")
            self.assertTrue(art.render_illustration(self.story, self.beats, 4, "audio", out, "ffmpeg"))
            self.assertNotIn("visual_review", self.story)
            self.assertEqual(out.read_bytes(), b"verified")
            self.assertEqual(self.story["illustration"]["height"], 1920)
