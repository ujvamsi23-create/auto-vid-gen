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

    def youtube_request(self):
        self.settings.enable_instagram_upload = False
        self.settings.enable_youtube_upload = True
        self.settings.youtube_client_id = self.settings.youtube_client_secret = "test"
        self.settings.youtube_refresh_token = "test"
        self.settings.youtube_privacy_status = "private"
        self.enterContext(patch("google.oauth2.credentials.Credentials"))
        build = self.enterContext(patch("googleapiclient.discovery.build"))
        return build.return_value.videos.return_value.insert

    @patch("src.uploader.time.sleep")
    def test_lost_final_response_probes_existing_youtube_session(self, sleep):
        from googleapiclient.http import HttpRequest
        from httplib2 import Response
        import json

        insert = self.youtube_request()
        session = "https://youtube.test/resumable"
        http = Mock()
        http.request.side_effect = [
            (Response({"status": "200", "location": session}), b""),
            ConnectionResetError("lost response"),
            (Response({"status": "200"}), b'{"id":"accepted"}'),
        ]
        insert.side_effect = lambda **kwargs: HttpRequest(
            http, lambda resp, body: json.loads(body), "https://youtube.test/init",
            method="POST", body=b"{}", resumable=kwargs["media_body"],
        )
        result = self.sender.publish_all(self.path, self.package)
        self.assertEqual(result.youtube_url, "https://youtube.com/shorts/accepted", result.errors)
        self.assertEqual(self.sender.publish_all(self.path, self.package).youtube_url, result.youtube_url)
        insert.assert_called_once()
        self.assertTrue(insert.call_args.kwargs["media_body"].stream().closed)
        sleep.assert_called_once_with(2)
        self.assertEqual(http.request.call_count, 3)
        probe = http.request.call_args
        self.assertEqual(probe.args[:2], (session, "PUT"))
        self.assertEqual(probe.kwargs["headers"]["Content-Range"], "bytes */6")

    @patch("src.uploader.time.sleep")
    def test_persistent_disconnect_is_bounded_and_keeps_youtube_receipt(self, sleep):
        insert = self.youtube_request()
        request = insert.return_value
        request.resumable_uri = "https://youtube.test/resumable"
        request.next_chunk.side_effect = ConnectionResetError("SECRET")
        result = self.sender.publish_all(self.path, self.package)
        self.assertTrue(result.youtube_interrupted)
        self.assertFalse(result.quota_or_policy_halt)
        self.assertIn("Verify publication manually", result.errors[0])
        self.assertNotIn("SECRET", result.errors[0])
        self.assertEqual(request.next_chunk.call_count, 4)
        self.assertEqual(sleep.call_count, 3)
        self.assertTrue(insert.call_args.kwargs["media_body"].stream().closed)
        self.assertIsNone(self.sender.publish_all(self.path, self.package).youtube_url)
        insert.assert_called_once()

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
