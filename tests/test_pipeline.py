"""Unit tests for core auto-vid-gen logic (runs without external GPU/API dependencies)."""

from __future__ import annotations

import json
import logging
import tempfile
import unittest
import wave
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from src.catchup import build_catchup_formats, retry_missed_uploads
from src.clip_farmer import ClipFarmGenerator
from src.config import Settings
from src.db import HistoryDB, compute_topic_hash, normalize_topic
from src.longform_renderer import _fmt_chapter_ts
from src.media_utils import (
    _group_word_beats,
    _group_word_boundaries,
    blend_crossfade,
    create_gradient_backdrop,
    ken_burns_crop,
)
from src.music_gen import build_voice_bgm_filter, generate_ambient_music
from src.news_scraper import PublicNewsScraper, extract_article_paragraphs
from src.notifier import Notifier
from src.preview import _theme_for_story, _voice_for_genre
from src.safety_filter import SafetyPolicyError, is_safe_candidate, validate_package_safety
from src.script_gen import ScriptGenerator
from src.seed_ingestor import SeedIngestor
from src.storage_cleaner import cleanup_published_videos
from src.thumbnails import check_image, generate_open_source_thumbnail
from src.uploader import Uploader


class TestHistoryAndValidation(unittest.TestCase):
    """Verify topic deduplication, SQLite state persistence, research, and optimization helpers."""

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

    def test_seed_ingestor_parses_rss_and_atom(self) -> None:
        rss_xml = """<rss version="2.0"><channel><item>
            <title>New Matrix Engine Cuts Inference Latency</title>
            <description>4-bit kernels achieve 2x throughput on edge CPUs.</description>
        </item></channel></rss>"""
        seeds = SeedIngestor.parse_rss_xml(rss_xml, limit=3)
        self.assertEqual(len(seeds), 1)
        self.assertIn("New Matrix Engine Cuts Inference Latency", seeds[0])

        atom_xml = """<feed xmlns="http://www.w3.org/2005/Atom"><entry>
            <title>Zero-Copy Ring Buffers Explained</title>
            <summary>Lock-free queues for high-frequency telemetry.</summary>
        </entry></feed>"""
        atom_seeds = SeedIngestor.parse_rss_xml(atom_xml, limit=3)
        self.assertEqual(len(atom_seeds), 1)
        self.assertIn("Zero-Copy Ring Buffers Explained", atom_seeds[0])

    def test_schema_and_scene_normalization(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            settings = Settings(data_dir=Path(tmp), db_path=Path(tmp) / "h.db", scene_count=10, target_duration_sec=60)
            gen = ScriptGenerator(settings, HistoryDB(settings.db_path), logging.getLogger(__name__))
            schema = gen._build_response_schema()
            self.assertEqual(schema["properties"]["scenes"]["minItems"], 10)
            self.assertEqual(schema["properties"]["scenes"]["maxItems"], 10)

            pkg = {
                "hashtags": ["ai shorts", "#tech"],
                "scenes": [
                    {"scene_number": 99, "duration_seconds": 4, "visual_prompt": "Cube view", "motion_hint": ""}
                    for _ in range(10)
                ],
            }
            gen._normalize_package(pkg, scene_count=10, target_duration=60)
            self.assertEqual([s["scene_number"] for s in pkg["scenes"]], list(range(1, 11)))
            self.assertEqual(len({s["visual_prompt"] for s in pkg["scenes"]}), 10)
            self.assertAlmostEqual(sum(s["duration_seconds"] for s in pkg["scenes"]), 60.0, places=2)
            self.assertEqual(pkg["hashtags"], ["#aishorts", "#tech"])

    @patch("src.notifier.requests.post")
    def test_notifier_dispatches_webhook(self, mock_post: Mock) -> None:
        settings = Settings(alert_webhook_url="https://hooks.example.test/abc")
        notifier = Notifier(settings, logging.getLogger(__name__))
        notifier.send("Published", "Short live", level="info", extra={"youtube_url": "https://yt.example/1"})
        mock_post.assert_called_once()
        body = mock_post.call_args.kwargs["json"]
        self.assertIn("Published", body["text"])
        self.assertIn("https://yt.example/1", body["content"])

    @patch("src.uploader.requests.post")
    @patch("src.uploader.requests.get")
    def test_uploader_excludes_links_from_ig_caption(self, mock_get: Mock, mock_post: Mock) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mp4 = Path(tmp) / "clip.mp4"
            mp4.write_bytes(b"mp4data")
            settings = SimpleNamespace(
                enable_youtube_upload=False,
                enable_instagram_upload=True,
                instagram_user_id="12345",
                instagram_access_token="tok",
                instagram_public_base_url="",
                monetization_cta="Join our newsletter -> https://example.com",
                data_dir=Path(tmp),
            )
            mock_post.side_effect = [
                Mock(**{"json.return_value": {"id": "1", "uri": "https://rupload.facebook.com/ig-api-upload/v25.0/1"}}),
                Mock(**{"json.return_value": {"success": True}}),
                Mock(**{"json.return_value": {"id": "99"}}),
            ]
            mock_get.side_effect = [
                Mock(**{"json.return_value": {"status_code": "FINISHED"}}),
                Mock(**{"json.return_value": {"permalink": "https://instagram.com/reel/99"}}),
            ]
            report = Uploader(settings, logging.getLogger(__name__)).publish_all(
                mp4, {"title": "Test", "description": "Desc", "hashtags": ["#tech"]}
            )
            self.assertEqual(report.instagram_url, "https://instagram.com/reel/99")
            caption_sent = mock_post.call_args_list[0].kwargs["data"]["caption"]
            self.assertIn("Desc", caption_sent)
            self.assertNotIn("https://", caption_sent)

    def test_multi_genre_rotation_and_voice_themes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            settings = Settings(
                data_dir=Path(tmp),
                db_path=Path(tmp) / "h.db",
                niche="multi-genre",
                channel_genres="sci-fi,mystery,history,cosmos,future-tech,psychology",
            )
            gen = ScriptGenerator(settings, HistoryDB(settings.db_path), logging.getLogger(__name__))
            picked = [gen._pick_genre(i)[0] for i in range(6)]
            self.assertEqual(picked, ["sci-fi", "mystery", "history", "cosmos", "future-tech", "psychology"])
            for g in picked:
                theme = _theme_for_story({"genre": g})
                voice, _rate = _voice_for_genre(g)
                self.assertEqual(len(theme), 5)
                self.assertIn("Neural", voice)

    def test_public_news_scraper_html_and_rss(self) -> None:
        html_doc = """<html><body><nav>Skip menu</nav>
        <p>Short.</p>
        <p>Diplomatic negotiators met in Geneva to finalize a landmark maritime trade corridor agreement affecting global shipping lanes.</p>
        <script>var secret = 1;</script></body></html>"""
        paras = extract_article_paragraphs(html_doc)
        self.assertEqual(len(paras), 1)
        self.assertIn("maritime trade corridor", paras[0])

        rss = """<rss><channel><item>
            <title>Summit Opens on Red Sea Shipping</title>
            <link>https://feeds.bbci.co.uk/news/world-1</link>
            <description>Leaders review maritime security protocols.</description>
            <pubDate>Sun, 20 Dec 2026 10:00:00 GMT</pubDate>
        </item></channel></rss>"""
        items = PublicNewsScraper.parse_feed_items(rss, "https://feeds.bbci.co.uk/news/world/rss.xml")
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["source_name"], "feeds.bbci.co.uk")
        self.assertEqual(_fmt_chapter_ts(125.4), "02:05")

    @patch("src.uploader.Uploader.upload_youtube_short")
    @patch("src.uploader.Uploader.upload_instagram_reel")
    def test_longform_publish_skips_instagram(self, mock_ig: Mock, mock_yt: Mock) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mp4 = Path(tmp) / "doc.mp4"
            mp4.write_bytes(b"video16x9")
            mock_yt.return_value = "https://youtube.com/watch?v=doc123"
            settings = SimpleNamespace(
                enable_youtube_upload=True,
                enable_instagram_upload=True,
                data_dir=Path(tmp),
            )
            pkg = {
                "format": "16:9",
                "genre": "geopolitics",
                "title": "The Strait That Moves Global Energy",
                "description": "Documentary breakdown.",
                "chapters": [{"chapter_number": 1, "chapter_title": "Overview"}],
            }
            report = Uploader(settings, logging.getLogger(__name__)).publish_all(mp4, pkg)
            self.assertEqual(report.youtube_url, "https://youtube.com/watch?v=doc123")
            mock_ig.assert_not_called()

    def test_safety_filter_blocks_controversy_defamation_and_verbatim_copy(self) -> None:
        self.assertFalse(is_safe_candidate("Airstrike and casualties reported near port"))
        self.assertFalse(is_safe_candidate("Minister indicted in corruption scandal and bribery probe"))
        self.assertFalse(is_safe_candidate("Drug-carrying drones leave border region gripped by addiction"))
        self.assertTrue(is_safe_candidate("New maritime trade treaty links Asian and European rail corridors"))

        bad_pkg = {
            "topic": "Canal economics",
            "title": "How Canals Shape Trade",
            "description": "Overview",
            "narration": "Officials accused of embezzlement faced protests.",
        }
        with self.assertRaises(SafetyPolicyError):
            validate_package_safety(bad_pkg)

        source = ["The Panama Canal connects the Atlantic and Pacific oceans through a series of engineered locks."]
        copied_pkg = {
            "topic": "Panama Canal",
            "title": "Engineering the Locks",
            "description": "Overview",
            "narration": "The Panama Canal connects the Atlantic and Pacific oceans through a series of engineered locks.",
        }
        with self.assertRaises(SafetyPolicyError):
            validate_package_safety(copied_pkg, source_facts=source)

        safe_pkg = {
            "topic": "Panama Canal engineering",
            "title": "How Giant Water Locks Lift Cargo Ships",
            "description": "An educational look at maritime geography and trade corridors.",
            "narration": "Every day, massive container vessels cross an elevated freshwater lake between two oceans using gravity-fed chambers.",
        }
        validate_package_safety(safe_pkg, source_facts=source)

    def test_gapless_word_boundaries_and_ken_burns(self) -> None:
        from PIL import Image

        words = [("One", 0.1, 0.4), ("two", 0.45, 0.8), ("three", 0.85, 1.2), ("four", 1.25, 1.6), ("five", 1.65, 2.0)]
        beats = _group_word_boundaries(words, total_duration=2.4, words_per_beat=2)
        self.assertEqual(len(beats), 3)
        self.assertEqual(beats[0][1], 0.0)
        self.assertEqual(beats[0][2], beats[1][1])
        self.assertEqual(beats[1][2], beats[2][1])
        self.assertEqual(beats[2][2], 2.4)

        oversized = Image.new("RGB", (1060, 650), "#102030")
        for variant in range(4):
            cropped = ken_burns_crop(oversized, 896, 556, progress=0.5, variant=variant)
            self.assertEqual(cropped.size, (896, 556))

        beats_with_words = _group_word_beats(words, total_duration=2.4, words_per_beat=2)
        self.assertEqual(len(beats_with_words[0][3]), 2)
        bg = create_gradient_backdrop(320, 180, "#080f1d", "#38bdf8", "#f59e0b")
        fg = create_gradient_backdrop(320, 180, "#130f0c", "#fbbf24")
        self.assertEqual(bg.size, (320, 180))
        blended = blend_crossfade(bg, fg, frame_in_slot=3, transition_frames=8)
        self.assertEqual(blended.size, (320, 180))

    def test_ambient_music_generation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_wav = Path(tmp) / "bgm.wav"
            generate_ambient_music(duration_sec=3.0, genre="geopolitics", out_wav=out_wav)
            self.assertTrue(out_wav.exists())
            with wave.open(str(out_wav), "rb") as w:
                self.assertEqual(w.getframerate(), 48000)
                self.assertIn(w.getnchannels(), (1, 2))
                self.assertGreater(w.getnframes(), 48000 * 2)
                raw = w.readframes(w.getnframes())
            self.assertTrue(any(b != 0 for b in raw))

    def test_cleanup_deletes_only_published_videos_and_stale_uuid_tmp(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            out_dir = root / "output"
            tmp_dir = root / "tmp"
            out_dir.mkdir()
            tmp_dir.mkdir()

            db = HistoryDB(root / "history.db")
            pub_id = "11111111-1111-1111-1111-111111111111"
            fail_id = "22222222-2222-2222-2222-222222222222"
            db.reserve_episode(pub_id, {"topic": "Topic published", "title": "Published Title"})
            db.reserve_episode(fail_id, {"topic": "Topic failed upload", "title": "Failed Title"})

            pub_mp4 = out_dir / f"{pub_id}.mp4"
            fail_mp4 = out_dir / f"{fail_id}.mp4"
            pub_mp4.write_bytes(b"a" * 4096)
            fail_mp4.write_bytes(b"b" * 2048)

            db.update_episode(
                pub_id,
                status="PUBLISHED",
                video_path=str(pub_mp4),
                youtube_url="https://youtube.com/watch?v=ok123",
            )
            db.update_episode(
                fail_id,
                status="UPLOAD_FAILED",
                video_path=str(fail_mp4),
                error_message="quota",
            )

            stale_uuid = tmp_dir / "33333333-3333-3333-3333-333333333333"
            stale_uuid.mkdir()
            (stale_uuid / "frame.bin").write_bytes(b"x" * 1024)
            lab_dir = tmp_dir / "model-lab"
            lab_dir.mkdir()
            (lab_dir / "keep.log").write_text("keep", encoding="utf-8")

            stats = cleanup_published_videos(db=db, output_dir=out_dir, tmp_dir=tmp_dir, stale_tmp_hours=0.0)
            self.assertEqual(stats.deleted_videos, 1)
            self.assertEqual(stats.deleted_temp_dirs, 1)
            self.assertFalse(pub_mp4.exists())
            self.assertTrue(fail_mp4.exists())
            self.assertFalse(stale_uuid.exists())
            self.assertTrue((lab_dir / "keep.log").exists())
            self.assertEqual(db.get_published_videos_on_disk(), [])

    def test_catchup_plan_and_missed_upload_replay(self) -> None:
        plan = build_catchup_formats(
            short_24h=1,
            longform_24h=1,
            short_target=2,
            longform_target=4,
            max_runs=3,
        )
        self.assertEqual(plan, ["longform", "short", "longform"])
        self.assertEqual(build_catchup_formats(2, 4, 2, 4, 3), [])

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            out_dir = root / "output"
            out_dir.mkdir()
            db = HistoryDB(root / "history.db")
            rid = "44444444-4444-4444-4444-444444444444"
            mp4 = out_dir / f"{rid}.mp4"
            mp4.write_bytes(b"video-bytes")
            pkg = {"topic": "Trade straits", "title": "Strait Logistics", "description": "Info", "format": "16:9"}
            db.reserve_episode(rid, pkg)
            db.update_episode(rid, status="UPLOAD_FAILED", video_path=str(mp4), error_message="offline")

            mock_uploader = Mock()
            mock_uploader.publish_all.return_value = SimpleNamespace(
                youtube_url="https://youtube.com/watch?v=catchup99",
                instagram_url=None,
                errors=[],
                quota_or_policy_halt=False,
            )
            fake_runner = SimpleNamespace(
                skip_upload=False,
                settings=SimpleNamespace(enable_youtube_upload=True, cleanup_video_after_upload=True),
                db=db,
                uploader=mock_uploader,
                logger=logging.getLogger(__name__),
            )
            retried = retry_missed_uploads(fake_runner)
            self.assertEqual(retried, 1)
            self.assertFalse(mp4.exists())
            self.assertEqual(db.get_recent_published_counts_24h(), (0, 1))

    def test_jaccard_dedup_cooldown_thumbnail_and_clip_farm(self) -> None:
        self.assertIn("sidechaincompress", build_voice_bgm_filter())
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db = HistoryDB(root / "history.db")
            db.reserve_episode("ep-1", {"topic": "Why Your Brain Lies About Truth", "title": "Brain Lies"})
            self.assertTrue(db.is_duplicate_topic("Your Brain Is Lying To You Right Now"))
            self.assertFalse(db.is_duplicate_topic("Deep Ocean Vent Chemistry"))

            db.set_upload_cooldown(2.0, "uploadLimitExceeded")
            self.assertGreater(db.get_upload_cooldown_remaining(), 3600.0)

            settings = Settings(data_dir=root, db_path=root / "history.db", enable_youtube_upload=True, ollama_model="qwen2.5:7b")
            rid = "55555555-5555-5555-5555-555555555555"
            db.reserve_episode(rid, {
                "topic": "Panama Canal lock engineering",
                "title": "How Giant Locks Lift Ships",
                "format": "16:9",
                "chapters": [{"chapter_title": "Gravity Water Gates"}],
            })
            job = {"run": rid, "title": "How Giant Locks Lift Ships", "topic": "Panama Canal", "chapters": ["Gravity Water Gates"], "artwork": None}
            with patch("src.thumbnails._design_thumbnail_concept", return_value={"line1": "GIANT LOCKS", "line2": "LIFT SHIPS", "query": "canal", "accent": "#FACC15"}), \
                 patch("src.thumbnails._fetch_open_source_cover_image", return_value=create_gradient_backdrop(1280, 720, "#070c1a", "#38bdf8")):
                out_jpg = generate_open_source_thumbnail(settings, job)
            self.assertIsNotNone(out_jpg)
            check_image(out_jpg.read_bytes())

            db.reserve_episode("ep-3", {"topic": "Quantum lasers", "title": "Lasers"})
            gen = ClipFarmGenerator(settings, db, logging.getLogger(__name__))
            skit = {
                "topic": "Smart fridge charging rent",
                "title": "When Your Fridge Wants Tips",
                "description": "Original comedy skit.",
                "hashtags": ["#comedy", "#shorts"],
                "clip_query": "retro kitchen robot",
                "dialogue": [
                    {"speaker": "ROHAN", "line": "Why did my smart fridge lock the milk?"},
                    {"speaker": "NOVA", "line": "Please select a twenty percent cooling tip."},
                    {"speaker": "MISHRA", "line": "In my day ice stayed quiet!"},
                    {"speaker": "ROHAN", "line": "Just open the door!"},
                    {"speaker": "NOVA", "line": "Compliment accepted. Cooling paused."},
                    {"speaker": "MISHRA", "line": "Unplug it immediately."},
                ],
            }
            with patch("src.clip_farmer.generate_ollama", return_value={"response": json.dumps(skit)}):
                pkg = gen.generate_package("clip-run-1", video_format="clip_short")
            self.assertTrue(pkg["is_clip_farm"])
            self.assertEqual(pkg["format"], "9:16")


if __name__ == "__main__":
    unittest.main()
