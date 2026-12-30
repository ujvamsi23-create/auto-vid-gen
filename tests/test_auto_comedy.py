import hashlib
import json
import logging
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from src import auto_comedy as auto
from src import comedy_sources as sources
from src.config import Settings
from src.creator_clips import next_cut, _validate_spec, source_file
from src.db import HistoryDB
from src.render_guardrails import editorial_issue

CHANNEL = next(iter(sources.CHANNELS))
PAGE = "/free-stock-video/man-dancing-in-the-mirror-101308/"
URL = sources.BASE + PAGE
FEED = """<feed><entry><channelId>{}</channelId><title>My interview</title>
<videoId>abcDEF12345</videoId><published>2026-12-01T10:00:00Z</published>
<statistics views="202123"/><description>{} https://example.org/clip.mp4</description>
</entry></feed>""".format(CHANNEL, URL)


def receipt():
    return dict(item="101308", page=URL, duration=22, size=[1080, 1920], file="mixkit-101308.mp4",
                sha256=hashlib.sha256(b"video").hexdigest(),
                record={"@type": "VideoObject", "@id": URL+"#video", "copyrightNotice": "Free",
                        "isAccessibleForFree": True, "encodingFormat": "video/mp4",
                        "name": "Man dancing in the mirror", "license": sources.LICENSE})


class ComedyFeed(unittest.TestCase):
    def test_recent_popularity_is_private_and_only_approved_links_are_used(self):
        def parse(xml):
            return sources.trends(xml.encode(), CHANNEL, datetime(2026, 12, 12, tzinfo=timezone.utc))
        trend, = parse(FEED)
        self.assertEqual(trend["theme"], "interview")
        self.assertEqual(trend["credits"], [PAGE])
        self.assertNotIn("title", trend)
        for old, new in (("202123", "100"), ("2026-12-01", "2025-12-01"), ("2026-12-01", "2027-01-01"),
                         (CHANNEL, "impostor"), ("My interview", "#ad Interview")):
            self.assertEqual(parse(FEED.replace(old, new)), [])
        self.assertFalse(sources._credits("https://notmixkit.co" + PAGE + " https://example.org"))
        self.assertFalse(sources._credits(URL + "../files"))
        self.assertFalse(auto._match("/free-stock-video/children-shopping-123/", [("shopping", None)]))

    def test_exact_license_and_resolution_required(self):
        row = receipt()["record"]
        self.assertTrue(sources.free_video(row, URL))
        for key, val in [("copyrightNotice", "Restricted"), ("license", "CC0"), ("isAccessibleForFree", 1),
                         ("@id", URL+"other"), ("encodingFormat", "video/webm")]:
            self.assertFalse(sources.free_video({**row, key: val}, URL))
        html = ('Mixkit Stock Video Free License<script type="application/ld+json">' +
                json.dumps({"@graph": [{**row, "duration": "PT0M22S"}]}) + '</script>'
                '<input data-size="23" data-label="Full HD" '
                'value="/free-stock-video/download/101308/?context=sidebar&amp;type=1080p">')
        with patch.object(sources, "_read", return_value=html.encode()):
            self.assertEqual(sources.metadata(PAGE)["item"], "101308")
        for bad in (html.replace("Full HD", "720p"), html.replace("22S", "8S"),
                    html.replace("videoFree", "videoRestricted"), html.replace("1080p", "720p")):
            with patch.object(sources, "_read", return_value=bad.encode()):
                self.assertIsNone(sources.metadata(PAGE))
        with patch.object(sources, "_read", return_value=b'<a data-download--modal-url-value="https://evil.org/"/>'):
            with self.assertRaises(ValueError):
                sources.asset_url({**receipt(), "action": "/test"})

    def test_only_silent_master_allowed(self):
        for tag in (b"vide", b"soun", b"videsoun"):
            box = b"moov" + tag
            data = b"0000ftyp" + (len(box)+4).to_bytes(4, "big") + box
            with patch.object(sources, "_metadata_range", return_value=(data, 1234)):
                if tag == b"vide":
                    self.assertEqual(sources.silent_size("url"), 1234)
                else:
                    with self.assertRaises(ValueError):
                        sources.silent_size("url")


class AutomaticShort(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        folder = Path(temp.name)
        self.s = Settings(data_dir=folder, db_path=folder/"test.db", enable_youtube_upload=False)
        self.db = HistoryDB(self.s.db_path)
        self.root = folder/"creator_clips"
        self.root.mkdir()
        self.flag = self.root/"automatic.enabled"
        self.flag.touch()
        self.report = {"trends": [{"theme": "interview", "video_id": "abcDEF12345",
                                   "views": 9000000, "credits": [PAGE]}]}
        self.log = logging.getLogger("test.automatic")

    def prepare(self):
        data = receipt()
        (self.root/data["file"]).write_bytes(b"video")
        sources.save(self.root/"mixkit-101308.json", data)
        with patch.object(sources, "discover", return_value=self.report), \
             patch.object(sources, "metadata", return_value=data), \
             patch.object(sources, "listing", side_effect=AssertionError("expected credit first")), \
             patch.object(sources, "download", return_value=data) as download:
            pkg = next_cut(self.s, self.db, False)
            self.assertIsNotNone(pkg)
            self.assertEqual(next_cut(self.s, self.db, False), pkg)
            download.assert_called_once()
        return pkg

    def test_hands_free_restart_then_reservation_prevents_duplicate(self):
        pkg = self.prepare()
        self.assertEqual(pkg["mode"], "auto_comedy")
        self.assertNotIn("views", pkg["creator_cut"])
        self.assertEqual(pkg["creator_cut"]["trend"]["views"], 9000000)
        for field in ("narration", "title", "description"):
            self.assertNotIn("http", pkg[field])
            self.assertNotIn("abcDEF", pkg[field])
        pkg["short_audio"] = {"voice": "Narrator", "timed_words": 55, "wpm": 160}
        self.assertEqual(editorial_issue(pkg), "")
        self.db.reserve_episode("one", pkg)
        with patch.object(sources, "discover", return_value=self.report), \
             patch.object(sources, "listing") as listing:
            self.assertIsNone(next_cut(self.s, self.db, False))
            listing.assert_not_called()

    def test_no_network_on_long_or_disabled_and_graceful_outage(self):
        with patch.object(sources, "discover", side_effect=ValueError("offline")) as discover:
            self.assertIsNone(next_cut(self.s, self.db, True))
            with self.assertLogs("test.automatic", level="ERROR"):
                self.assertIsNone(next_cut(self.s, self.db, False, self.log))
            self.flag.unlink()
            self.assertIsNone(next_cut(self.s, self.db, False))
            discover.assert_called_once()

    def test_no_self_approval_tampering_or_hash_substitution(self):
        spec = self.prepare()["creator_cut"]
        with self.assertRaises(ValueError):
            _validate_spec({**spec, "approved": True}, self.root)
        record = receipt()
        record["record"]["copyrightNotice"] = "Restricted"
        sources.save(self.root/"mixkit-101308.json", record)
        with self.assertRaises(ValueError):
            _validate_spec(spec, self.root, automatic=True)
        (self.root/spec["file"]).write_bytes(b"other")
        with self.assertRaises(ValueError):
            source_file(self.root, spec)

    def test_timing_and_starter_lengths(self):
        for _, _, text in auto.STARTERS.values():
            self.assertGreaterEqual(len(text.split()), 55)
            self.assertLessEqual(len(text.split()), 62)
        for duration in [19.5, 22.36, 85.7]:
            cuts = auto.timeline(duration, 22)
            self.assertTrue(all(1 <= b-a <= 10 for a,b in cuts))
            self.assertTrue(all(a[1] < b[0] for a,b in zip(cuts, cuts[1:])))
            self.assertLess(cuts[-1][1], duration)

    def test_shorter_picture_finishes_on_the_spoken_joke(self):
        from src.creator_clips import _subtitles
        text = next(iter(auto.STARTERS.values()))[-1]
        beats = [SimpleNamespace(word_timings=[(word, i*.375, i*.375+.35)
                                               for i, word in enumerate(text.split())])]
        self.assertEqual(auto.picture_duration(beats, text, 20.62, 21), 20.62)
        stop = auto.picture_duration(beats, text, 20.62, 13.55)
        self.assertTrue(.64 * 20.62 <= stop <= 13.55 * 1.30)
        with self.assertRaises(ValueError):
            auto.picture_duration(beats, text, 20.62, 7)
        sub = self.root/"sample.ass"
        _subtitles(sub, {"title": "Test", "rights": "mixkit-free", "narration": text},
                   beats, 20.62, 1080, 1920, picture=stop)
        script = sub.read_text(encoding="utf-8")
        self.assertEqual(script.count("Am I audible?"), 1)
        self.assertNotIn("http", script)
        self.assertIn("Dialogue: 2,", script)

    def test_fresh_script_after_starters_and_no_feed_text_in_prompt(self):
        state = {"theme": "friends", "cue": "friends", "scene": "friends-walking-untrusted-197",
                 "trend": {"title": "untrusted"}}
        response = {"title": "Almost There", "topic": "A visit from a friend",
                    "narration": next(iter(auto.STARTERS.values()))[-1]}
        with patch("src.ollama_client.generate", return_value={"response": json.dumps(response)}) as model:
            result = auto._write(self.s, self.db, state, self.log)
        self.assertEqual(result[0], "Almost There")
        prompt = model.call_args.args[1]["prompt"]
        self.assertNotIn("untrusted", prompt)
        self.assertIn("walking", prompt)

    def test_uncredited_trend_falls_back_to_verified_stock_and_limits_requests(self):
        item = receipt()
        self.report["trends"][0].pop("credits")
        with patch.object(sources, "listing", return_value=[PAGE]), \
             patch.object(sources, "metadata", return_value=item), \
             patch.object(sources, "download", side_effect=ValueError("bad metadata")) as fetch:
            self.assertIsNone(auto._choose(self.root, self.db, self.report, self.log))
            self.assertIsNone(auto._choose(self.root, self.db, self.report, self.log))
            fetch.assert_called_once()
        self.assertFalse((self.root/"approved").exists())
