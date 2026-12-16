"""Offline API simulations. No accounts or model downloads required."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import requests
from src.uploader import Uploader


def response(**payload):
    return Mock(**{"json.return_value": payload})


class PublishTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "a.mp4"
        self.path.write_bytes(b"render")
        self.settings = SimpleNamespace(
            enable_youtube_upload=False, enable_instagram_upload=True,
            instagram_user_id="123", instagram_access_token="SECRET",
            instagram_public_base_url="", data_dir=Path(tmp.name),
        )
        self.sender = Uploader(self.settings, Mock())
        self.package = {"title": "Original", "description": "Story"}

    @patch("src.uploader.requests.post")
    @patch("src.uploader.requests.get")
    def test_local_transfer_and_permalink_failure(self, get, post):
        post.side_effect = [response(id="1", uri="https://rupload.facebook.com/ig-api-upload/v25.0/1"),
                            response(success=True), response(id="2")]
        get.side_effect = [response(status_code="FINISHED"), requests.Timeout()]
        for _ in range(2):
            result = self.sender.publish_all(self.path, self.package)
            self.assertEqual(result.instagram_url, "ig://media/2")
            self.assertFalse(result.errors)
        self.assertEqual(post.call_count, 3)
        self.assertEqual(post.call_args_list[1].kwargs["headers"]["file_size"], "6")
        self.assertNotIn("SECRET", str(get.call_args.args))

    @patch("src.uploader.requests.post")
    def test_untrusted_transfer_url_blocked(self, post):
        post.return_value = response(id="1", uri="https://example.com/abc")
        self.assertTrue(self.sender.publish_all(self.path, self.package).errors)
        post.assert_called_once()

    def test_unknown_submission_never_replayed(self):
        def lost(path, package, reserve):
            reserve()
            raise requests.Timeout("SECRET")
        self.sender.upload_instagram_reel = Mock(side_effect=lost)
        for _ in range(2):
            result = self.sender.publish_all(self.path, self.package)
            self.assertTrue(result.quota_or_policy_halt)
            self.assertNotIn("SECRET", str(result.errors))
        self.sender.upload_instagram_reel.assert_called_once()

    def test_replay_only_failed_platform(self):
        self.settings.enable_youtube_upload = True
        def success(path, package, reserve):
            reserve()
            return "youtube"
        self.sender.upload_youtube_short = Mock(side_effect=success)
        self.sender.upload_instagram_reel = Mock(side_effect=ValueError("bad settings"))
        first = self.sender.publish_all(self.path, self.package)
        self.assertTrue(first.errors)
        self.assertFalse(first.quota_or_policy_halt)
        def fixed(path, package, reserve):
            reserve()
            return "instagram"
        self.sender.upload_instagram_reel.side_effect = fixed
        second = self.sender.publish_all(self.path, self.package)
        self.assertEqual((second.youtube_url, second.instagram_url), ("youtube", "instagram"))
        self.sender.upload_youtube_short.assert_called_once()
