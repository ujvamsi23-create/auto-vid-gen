"""Offline fixtures only. No publication or third-party video downloads."""
import json
import logging
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from src import original_comedy as clips
from src import original_sources as sources
from src.config import Settings
from src.db import HistoryDB
from src.render_guardrails import editorial_issue
from src.uploader import Uploader


DECLARATION = ("I filmed this myself. I release this video and its original audio under CC0 1.0. "
               "No music. https://archive.org/details/independent-comedy-test")
CHANNEL = next(iter(sources.CREATORS))


def lead(**overrides):
    return {"channel": CHANNEL, "creator": sources.CREATORS[CHANNEL], "title": "The missing chair",
            "views": 145321, "declaration": DECLARATION, "video_id": "ab12cd34ef5",
            "published": (datetime.now(timezone.utc) - timedelta(days=1)).isoformat(),
            "master": "independent-comedy-test", "provider": "archive", **overrides}


class Rights(unittest.TestCase):
    def test_explicit_full_release_only(self):
        self.assertTrue(sources.release(DECLARATION))
        self.assertTrue(sources.release("I own the video and original audio. CC0 1.0. No music."))
        for text in ("Creative Commons", "Free to share", "CC0. No music.",
                     DECLARATION.replace("No music.", ""), DECLARATION.replace(" and its original audio", ""),
                     DECLARATION.replace("CC0", "CC BY"), DECLARATION + " All rights reserved",
                     DECLARATION + " non-commercial", DECLARATION + " except the audio",
                     DECLARATION + " No reposting.", DECLARATION + " This is a compilation"):
            with self.subTest(text=text):
                self.assertFalse(sources.release(text))

    def test_only_authorized_download_owners(self):
        example = lead()
        self.assertEqual(sources._linked(example), example)
        for bad in ["evil.org", "archive.org.evil.example", "youtube.com", "127.0.0.1"]:
            self.assertIsNone(sources._linked(lead(declaration=DECLARATION.replace("archive.org", bad))))
            self.assertFalse(clips._permitted_url("https://" + bad + "/file.mp4"))
        for url in ["http://archive.org/file.mp4", "https://archive.org@evil.org/file.mp4",
                    "https://archive.org:5050/file.mp4", "https://upload.wikimedia.org/file.mp4"]:
            self.assertFalse(clips._permitted_url(url))
        self.assertTrue(clips._permitted_url("https://ia800000.us.archive.org/1/file.mp4"))
        self.assertIsNone(sources._linked(lead(declaration=DECLARATION+" https://archive.org/details/other")))

    def test_archive_owner_and_exactly_one_original(self):
        row = lead()
        data = {"metadata": {"mediatype": "movies", "identifier": row["master"],
                             "licenseurl": sources.CC0, "creator": row["creator"]},
                "files": [{"source": "original", "name": "video.mp4", "size": 12345}]}
        with patch.object(sources, "_read", side_effect=lambda *a, **kw: json.dumps(data)):
            self.assertTrue(sources.resolve(row)[0].endswith("/video.mp4"))
            for key, value in (("creator", "someone"), ("licenseurl", "CC BY"),
                               ("access-restricted-item", "true")):
                test = {**data["metadata"], key: value}
                with patch.dict(data, {"metadata": test}), self.assertRaises(ValueError):
                    sources.resolve(row)
            data["files"].append(data["files"][0])
            with self.assertRaises(ValueError):
                sources.resolve(row)

    def test_peertube_requires_matching_live_release(self):
        key = "aperi.tube/091711f1-20ed-4d83-976e-4f33c7c828ff"
        uid = key.split("/")[1]
        video = {"uuid": uid, "licence": {"id": 7}, "privacy": {"id": 1}, "category": {"id": 9},
                 "nsfw": False, "name": "An odd appointment", "isLocal": True, "downloadEnabled": True,
                 "account": {"displayName": "First party", "host": "aperi.tube"}, "description": DECLARATION,
                 "files": [{"resolution": {"id": 1080}, "hasAudio": True, "size": 44355,
                            "fileDownloadUrl": "https://aperi.tube/download/web-videos/"+uid+"-1080.mp4"}]}
        row = lead(channel=None, creator="First party", provider="peertube", master=key)
        video.update(views=row["views"], publishedAt=row["published"], name=row["title"])
        with patch.object(sources, "_read", side_effect=lambda *a, **kw: json.dumps(video)):
            self.assertEqual(sources.resolve(row)[1], 44355)
            for k, v in (("nsfw", True), ("isLocal", False), ("licence", {"id": 1}), ("views", 3),
                         ("downloadEnabled", False), ("description", "free music")):
                with patch.dict(video, {k:v}), self.assertRaises(ValueError):
                    sources.resolve(row)

    def test_known_links_deleted_or_old_releases_fail(self):
        self.assertTrue(clips._eligible(lead()))
        self.assertFalse(clips._eligible(lead(views=99999)))
        stale = (datetime.now(timezone.utc)-timedelta(days=91)).isoformat()
        self.assertFalse(clips._eligible(lead(published=stale)))
        for text in ["https://example.org", "Music credits", "www.domain.net", "video link in bio"]:
            with self.assertRaises(ValueError):
                clips._check_text(text)


class Production(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.root = Path(td.name)
        self.cfg = Settings(data_dir=self.root, db_path=self.root/"test.db", enable_youtube_upload=False)
        self.db = HistoryDB(self.cfg.db_path)
        self.out = self.root/"video.mp4"
        self.log = logging.getLogger("test-original")
        (self.root/"creator_clips").mkdir()

    def _prepare(self, row):
        scan = {"eligible": [row], "unavailable": []}

        def render(source, out, kind, info):
            out.write_bytes(b"fixture picture with original audio")
            return {"sound": "source", "width": 1080, "height": 1920, "mean_volume_db": -23}

        with patch.object(sources, "discover", return_value=scan), \
             patch.object(sources, "resolve", return_value=("url", 6000)), \
             patch.object(clips, "_download", side_effect=lambda url, size, path: path.write_bytes(b"fixture")), \
             patch.object(clips, "_probe", return_value=(1080, 1920, 24, "aac")), \
             patch.object(clips, "_review", return_value={"speech_checked": True, "frames_checked": 30}), \
             patch.object(clips, "_encode", side_effect=render):
            return clips.prepare(self.cfg, self.db, "clip_short", self.out, self.log)

    def test_no_narration_replay_or_substitution(self):
        package = self._prepare(lead())
        self.assertIsNotNone(package)
        self.assertEqual(editorial_issue(package), "")
        self.assertEqual(clips.release_issue(package, self.out, self.root), "")
        self.assertNotIn("narration", package)
        self.assertNotIn("http", package["description"])
        self.db.reserve_episode("once", package)
        self.assertIsNone(self._prepare(lead()))
        self.out.write_bytes(b"changed")
        self.assertTrue(clips.release_issue(package, self.out, self.root))
        self.assertTrue(editorial_issue({**package, "narration": "A narration"}))

    def test_none_found_or_network_failure_never_schedules_stock(self):
        with patch.object(sources, "_feed", side_effect=ValueError("503")), \
             patch.object(sources, "_peer_search", return_value=({}, [])), \
             patch.object(sources, "_archive_search", return_value={"count": 25}), \
             patch.object(clips, "_download") as download, self.assertLogs(self.log, level="WARNING"):
            for slot in ("clip_short", "clip_long"):
                self.assertIsNone(clips.prepare(self.cfg, self.db, slot, self.out, self.log))
            download.assert_not_called()
        self.assertEqual(self.db.get_retryable_uploads(), [])

    def test_original_sound_metadata_with_mock_youtube(self):
        package = self._prepare(lead())
        cfg = SimpleNamespace(data_dir=self.root, youtube_client_id="unit", youtube_client_secret="unit",
                              youtube_refresh_token="unit", youtube_privacy_status="private")
        uploader = Uploader(cfg, self.log)
        with patch("google.oauth2.credentials.Credentials"), patch("googleapiclient.discovery.build") as build, \
             patch.object(uploader, "_send_youtube_chunks", return_value="test123"):
            uploader.upload_youtube_short(self.out, package)
            body = build.return_value.videos.return_value.insert.call_args.kwargs["body"]
            self.assertFalse(body["status"]["containsSyntheticMedia"])
            self.assertNotIn("narration", body["snippet"]["description"])
            self.assertEqual(body["snippet"]["categoryId"], "23")
            self.out.write_bytes(b"unapproved")
            with self.assertRaises(ValueError):
                uploader.upload_youtube_short(self.out, package)
            self.assertEqual(build.call_count, 1)
