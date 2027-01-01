"""No live credentials, external traffic or uploads in this suite."""
import logging
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock, patch

from src import original_sources as source
from src import youtube_reader as reader
from scripts import connect_youtube_reader as consent


CHANNEL = next(iter(source.CREATORS))
CREATORS = {CHANNEL: source.CREATORS[CHANNEL]}
VIDEO = "awtK98r1234"
NOW = datetime.now(timezone.utc)
DATE = NOW.isoformat()


def item(channel=CHANNEL, views=123456, status="public"):
    return {"id": VIDEO, "statistics": {"viewCount": str(views)},
            "status": {"privacyStatus": status, "license": "creativeCommon"},
            "snippet": {"channelId": channel, "channelTitle": "Creator", "title": "Doorbell",
                        "description": "A popular sketch", "publishedAt": DATE}}


def result(*items):
    return Mock(status_code=200, **{"json.return_value": {"items": list(items)}})


class Api(unittest.TestCase):
    def test_reader_consent_verifies_access_before_writing(self):
        with tempfile.TemporaryDirectory() as td, patch.object(consent, "get_settings") as cfg, \
             patch.object(consent.InstalledAppFlow, "from_client_config") as flow, \
             patch.object(consent, "AuthorizedSession") as session:
            cfg.return_value.data_dir = Path(td)
            creds = flow.return_value.run_local_server.return_value
            creds.granted_scopes = [reader.READ]
            creds.refresh_token = "test-reader"
            get = session.return_value.__enter__.return_value.get
            get.return_value = Mock(status_code=403)
            target = Path(td) / "creator_clips" / ".youtube-reader-token"
            with self.assertRaises(ValueError):
                consent.connect()
            self.assertFalse(target.exists())
            get.return_value = result({"id": CHANNEL})
            consent.connect()
            self.assertEqual(target.read_text(), "test-reader")
            self.assertEqual(flow.call_args.kwargs["scopes"], [reader.READ])

    def test_verify_channel_before_associating_counts(self):
        for owner, views, privacy, expected in [(CHANNEL, 140000, "public", 1),
                ("someone-else", 140000, "public", 0), (CHANNEL, 140000, "private", 0),
                (CHANNEL, 99, "public", 0)]:
            session = Mock()
            session.get.side_effect = [
                result({"id": CHANNEL, "contentDetails": {"relatedPlaylists": {"uploads": "UUabc"}}}),
                result({"contentDetails": {"videoId": VIDEO, "videoPublishedAt": DATE}}),
                result(item(owner, views, privacy))]
            rows = reader.channel_posts(session, CREATORS, NOW, Mock())
            self.assertEqual(len(rows[CHANNEL]), expected)
            if expected:
                self.assertIsNone(source._linked(rows[CHANNEL][0]))
            self.assertTrue(all(x.args[0].startswith(reader.BASE) for x in session.get.call_args_list))

    def test_never_borrow_upload_token(self):
        with tempfile.TemporaryDirectory() as td, patch.dict("os.environ", {"YOUTUBE_REFRESH_TOKEN": "upload"}, clear=True):
            self.assertIsNone(reader.connect(Path(td)))

    def test_atom_normalizes_only_the_header(self):
        xml = ('<feed><channelId>'+CHANNEL[2:]+'</channelId><entry><channelId>'+CHANNEL+'</channelId>'
               '<videoId>'+VIDEO+'</videoId><title>Public</title><published>'+DATE+'</published>'
               '<statistics views="110000"/></entry></feed>').encode()
        with patch.object(source, "_read", return_value=xml):
            self.assertEqual(source._feed(CHANNEL, NOW)[0]["video_id"], VIDEO)
        with patch.object(source, "_read", return_value=xml.replace(CHANNEL.encode(), b"other")):
            self.assertEqual(source._feed(CHANNEL, NOW), [])


class Recovery(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.logger = logging.getLogger("feed-test")
        for m in (patch.object(source, "CREATORS", CREATORS), patch.object(source, "_archive_search", return_value={}),
                  patch.object(source, "_peer_search", return_value=({}, [])),
                  patch.object(source, "_reader_enabled", return_value=False)):
            m.start()
            self.addCleanup(m.stop)

    def test_503_retries_only_failed_requests_after_delay(self):
        with patch.object(source, "_feed", side_effect=[ValueError("Unexpected source response 503"), []]) as feed, \
             patch.object(source.time, "sleep") as sleep:
            report = source.discover(self.root, self.logger)
            self.assertEqual(report["channels"][CHANNEL]["via"], "atom_retry")
            self.assertEqual(report["unavailable"], [])
            self.assertEqual(feed.call_count, 2)
            sleep.assert_called_once_with(31)

    def test_reader_enabled_bypasses_failed_cache_and_broken_rss(self):
        with patch.object(source, "_feed", side_effect=ValueError("503")) as feed:
            first = source.discover(self.root, self.logger)
            self.assertIn(CHANNEL, first["unavailable"])
            with patch.object(source, "_reader_enabled", return_value=True), \
                 patch.object(reader, "connect", return_value=Mock()), \
                 patch.object(reader, "channel_posts", return_value={CHANNEL: []}), \
                 patch.object(reader, "open_comedy", return_value=[]):
                second = source.discover(self.root, self.logger)
                self.assertEqual(second["channels"][CHANNEL]["via"], "data_api")
                feed.assert_called_once()

    def test_stale_reports_never_trigger_publication(self):
        with patch.object(source, "_feed", return_value=[]):
            source.discover(self.root, self.logger)
        with patch.object(source, "_feed", side_effect=ValueError("Unavailable")):
            report = source.discover(self.root, self.logger, refresh=True)
        self.assertIn(CHANNEL, report["cached"])
        self.assertNotIn(CHANNEL, report["channels"])
        self.assertEqual(report["eligible"], [])

    def test_search_flag_or_archive_downloads_never_clear_a_video(self):
        report = {"eligible": []}
        source._append_candidates(report, [dict(video_id=VIDEO, declaration="CC BY, one million downloads")],
                                  public=True)
        self.assertFalse(report["eligible"])


class MoreSources(unittest.TestCase):
    def test_keyword_search_deduplicates_and_requires_a_comedy_tag_or_category(self):
        import json
        row = {"category": {"id": 7}, "licence": {"id": 7}, "nsfw": False,
               "account": {"host": "aperi.tube"}, "publishedAt": DATE, "views": 200,
               "uuid": "fixture", "name": "A funny conversation"}
        other = {**row, "uuid": "some other item", "name": "Random item", "views": 999}
        with patch.object(source, "_read", return_value=json.dumps({"data": [row, other]})):
            summary, results = source._peer_search(NOW)
            self.assertEqual(summary["count"], 1)
            self.assertEqual(summary["highest_views"], 200)
            self.assertEqual(results, [])
