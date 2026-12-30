"""Tests for pre-render framing, semantic clip alignment, tasteful subscribe CTAs, and stream audits."""

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image

from src.clip_farmer import fetch_claim_free_clips
from src.media_utils import TimedBeat, fit_visual_with_ambient_blur
from src.render_guardrails import (
    audit_rendered_video,
    compute_framing_plan,
    ensure_tasteful_subscribe_cta,
    has_subscribe_cta,
    score_clip_alignment,
    validate_pre_render_package,
)
from src.studio_gl import build_minimal_overlay, build_subscribe_overlay_png


class TestRenderGuardrails(unittest.TestCase):
    def test_aspect_framing_prevents_heavy_zoom_crop(self) -> None:
        # 16:9 clip into 9:16 vertical Short -> must choose ambient_fit (not 68% crop!)
        mismatch = compute_framing_plan(1920, 1080, 1080, 1920)
        self.assertEqual(mismatch.mode, "ambient_fit")
        self.assertGreater(mismatch.crop_loss_ratio, 0.5)
        self.assertIn("boxblur=", mismatch.ffmpeg_vf)

        # Matching portrait clip into 9:16 vertical Short -> cover fill
        matched = compute_framing_plan(1080, 1920, 1080, 1920)
        self.assertEqual(matched.mode, "cover")
        self.assertEqual(matched.crop_loss_ratio, 0.0)

        # Reject sub-SD junk assets before rendering
        with self.assertRaises(ValueError):
            compute_framing_plan(160, 120, 1080, 1920)

    def test_ambient_blur_preserves_landscape_photo_in_portrait(self) -> None:
        wide = Image.new("RGB", (1600, 900), (200, 60, 40))
        framed = fit_visual_with_ambient_blur(wide, 1080, 1920)
        self.assertEqual(framed.size, (1080, 1920))
        # Center stays bright red foreground; top edge is darkened/blurred ambient border
        self.assertGreater(framed.getpixel((540, 960))[0], 180)
        self.assertLess(framed.getpixel((540, 30))[0], 140)

    def test_clip_alignment_rejects_off_topic_matches(self) -> None:
        self.assertGreaterEqual(score_clip_alignment("nasa orbital satellite", "NASA Satellite Deployment in Orbit"), 0.5)
        self.assertEqual(score_clip_alignment("office coffee comedy", "Deep Space Nebula Telescope"), 0.0)

    def test_subscribe_cta_injected_tastefully_without_duplication(self) -> None:
        short_pkg = {
            "title": "Why Roman Concrete Lasts",
            "description": "Ancient engineering secrets.",
            "narration": "Steel crumbles in decades, while Roman piers grow stronger underwater. Volcanic ash locks seawater into healing crystals.",
        }
        ensure_tasteful_subscribe_cta(short_pkg, is_long=False)
        self.assertTrue(has_subscribe_cta(short_pkg["narration"]))
        self.assertIn("subscribe", short_pkg["description"].lower())

        once = short_pkg["narration"]
        ensure_tasteful_subscribe_cta(short_pkg, is_long=False)
        self.assertEqual(short_pkg["narration"], once)

        long_pkg = {
            "title": "Strait of Malacca Trade",
            "description": "Maritime choke point.",
            "narration": "Ships cross Malacca daily.",
            "chapters": [{"chapter_number": 1, "chapter_title": "Choke Point", "narration": "Ships cross Malacca daily."}],
        }
        ensure_tasteful_subscribe_cta(long_pkg, is_long=True)
        self.assertTrue(has_subscribe_cta(long_pkg["chapters"][-1]["narration"]))
        validate_pre_render_package(long_pkg, 1920, 1080)

    def test_subscribe_overlay_and_badge_png(self) -> None:
        beat = TimedBeat("Watch this twist unfold", 0.0, 1.5, 45)
        ov = build_minimal_overlay(
            width=1080,
            height=1920,
            title="Test",
            beat=beat,
            t_sec=0.5,
            frame_idx=120,
            fps=30,
            accent_hex="#38bdf8",
            show_subscribe_cta=True,
        )
        self.assertEqual(ov.size, (1080, 1920))
        with tempfile.TemporaryDirectory() as tmp:
            badge = build_subscribe_overlay_png(1080, 1920, "#38bdf8", Path(tmp) / "badge.png")
            self.assertTrue(badge.is_file())
            self.assertGreater(badge.stat().st_size, 500)

    def test_fetch_claim_free_clips_filters_misaligned_and_restricted_licenses(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            def fake_get(url, **kwargs):
                resp = mock.Mock()
                resp.raise_for_status = mock.Mock()
                if "images-api.nasa.gov" in url:
                    resp.json.return_value = {
                        "collection": {"items": [{"href": "https://nasa.example/m.json", "data": [{"title": "Unrelated Asteroid Rock"}]}]}
                    }
                elif "commons.wikimedia.org" in url:
                    resp.json.return_value = {"query": {"pages": {}}}
                elif "archive.org/advancedsearch" in url:
                    resp.json.return_value = {
                        "response": {
                            "docs": [
                                {"identifier": "bad_nc", "title": "Vintage Aviation Wind Tunnel", "licenseurl": "https://creativecommons.org/licenses/by-nc/4.0/"},
                                {"identifier": "silent_pd", "title": "Vintage Aviation Flight Test", "creator": "Prelinger",
                                 "collection": ["prelinger"], "sound": "Silent", "licenseurl": "https://creativecommons.org/publicdomain/mark/1.0/"},
                                {"identifier": "good_ccby", "title": "Vintage Aviation Flight Test", "creator": "Prelinger", "licenseurl": "https://creativecommons.org/licenses/by/4.0/"},
                            ]
                        }
                    }
                elif "archive.org/metadata/silent_pd" in url:
                    resp.json.return_value = {"result": [{"name": "flight.mp4", "size": 150000}]}
                else:
                    resp.content = b"0" * 120000
                return resp

            with mock.patch("src.clip_farmer.requests.get", side_effect=fake_get) as mock_get:
                clips = fetch_claim_free_clips("vintage aviation flight", Path(tmp), max_clips=3, min_alignment=0.25)
            self.assertEqual(len(clips), 1)
            self.assertEqual(clips[0].title, "Vintage Aviation Flight Test")
            self.assertIn("archive.org/details/silent_pd", clips[0].credit)
            self.assertFalse(any("good_ccby" in c.args[0] for c in mock_get.call_args_list))

    def test_audit_rendered_video_rejects_bad_dimensions_or_silence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "out.mp4"
            p.write_bytes(b"\x00" * 8192)
            fake_ff = mock.Mock(stderr="Duration: 00:00:12.00\nStream #0:0: Video: h264, yuv420p, 1080x1920\nmean_volume: -60.0 dB")
            with mock.patch("src.render_guardrails.subprocess.run", return_value=fake_ff):
                with self.assertRaises(RuntimeError):
                    audit_rendered_video(p, 1080, 1920, "ffmpeg")

            good_ff = mock.Mock(stderr="Duration: 00:00:12.00\nStream #0:0: Video: h264, yuv420p, 1080x1920\nmean_volume: -17.5 dB")
            with mock.patch("src.render_guardrails.subprocess.run", return_value=good_ff):
                info = audit_rendered_video(p, 1080, 1920, "ffmpeg")
            self.assertEqual(info["width"], 1080)
            self.assertEqual(info["mean_volume_db"], -17.5)


if __name__ == "__main__":
    unittest.main()
