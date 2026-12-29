"""Exercise the continuous worker and the upload queue without network access."""

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from main import PipelineRunner
from scripts import continuous
from src.catchup import retry_missed_uploads
from src.config import Settings
from src.db import HistoryDB


class RejectedUpload(Exception):
    def __init__(self, status, reason):
        self.resp = SimpleNamespace(status=status)
        self.content = json.dumps({"error": {"errors": [{"reason": reason}]}}).encode()


class UploadQueueTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.settings = Settings(
            base_dir=self.root, data_dir=self.root, logs_dir=self.root, tmp_dir=self.root,
            output_dir=self.root, db_path=self.root / "test.db", renderer="windows",
            enable_youtube_upload=True, enable_instagram_upload=False,
            cleanup_video_after_upload=True, alert_webhook_url="",
        )
        self.enterContext(patch("main.setup_logger"))
        self.enterContext(patch("src.thumbnails.after_publish"))
        self.enterContext(patch("requests.sessions.Session.request", side_effect=AssertionError("Offline test")))
        self.runner = PipelineRunner(self.settings, video_format="longform")
        self.db = self.runner.db
        self.upload = Mock()
        self.runner.uploader.upload_youtube_short = self.upload
        self.runner.longform_gen.generate_longform_package = self.reserve
        self.enterContext(patch("main.render_longform", self.render))

    def reserve(self, uid):
        package = {"topic": uid, "title": uid, "format": "16:9"}
        self.db.reserve_episode(uid, package)
        return package

    def render(self, package, path, settings):
        package["chapter_timestamps"] = ["00:00 Introduction"]
        path.write_bytes(package["title"].encode() * 64)
        return path

    def expire(self):
        with self.db._connect() as conn:
            conn.execute("UPDATE pipeline_state SET value='2000-01-01T00:00:00+00:00' "
                         "WHERE key='upload_cooldown_until'")

    def test_immediate_publish_before_another_generation_cycle(self):
        self.upload.return_value = "https://youtube.test/instant"
        self.assertEqual(self.runner.run_once(), 0)
        self.upload.assert_called_once()
        self.assertEqual(self.db.get_retryable_uploads(), [])
        with self.db._connect() as conn:
            row = conn.execute("SELECT status, youtube_url FROM episodes").fetchone()
        self.assertEqual(tuple(row), ("PUBLISHED", "https://youtube.test/instant"))

    def test_pending_release_is_independent_of_the_render_lock(self):
        from src.catchup import acquire_pipeline_lock
        self.db.set_upload_cooldown(1)
        self.runner.run_once()
        self.expire()
        self.upload.return_value = "https://youtube.test/ready"
        with acquire_pipeline_lock(self.root / "pipeline.lock", wait_sec=0):
            self.assertEqual(retry_missed_uploads(self.runner), 1)
        self.upload.assert_called_once()

    def test_limit_queues_new_renders_and_replays_oldest_first_after_restart(self):
        def at_limit(path, package, reserve):
            reserve()
            raise RejectedUpload(400, "uploadLimitExceeded")

        self.upload.side_effect = at_limit
        self.assertEqual(self.runner.run_once(), 0)
        self.assertGreater(self.db.get_upload_cooldown_remaining(), 0)
        self.assertFalse(self.db.is_halted())
        self.assertEqual(self.runner.run_once(), 0)
        self.assertEqual(retry_missed_uploads(self.runner), 0)
        self.upload.assert_called_once()
        pending = HistoryDB(self.settings.db_path).get_retryable_uploads()
        self.assertEqual(len(pending), 2)
        for item in pending:
            self.assertEqual(item["status"], "QUEUED_UPLOAD")
            self.assertTrue(Path(item["video_path"]).is_file())
            self.assertEqual(item["package"]["chapter_timestamps"], ["00:00 Introduction"])

        self.expire()
        self.assertEqual(retry_missed_uploads(self.runner), 0)
        self.assertEqual(self.upload.call_count, 2)
        self.assertEqual(len(self.db.get_retryable_uploads()), 2)
        self.expire()
        restarted = PipelineRunner(self.settings)
        sent = []

        def accepted(path, package, reserve):
            reserve()
            sent.append(package["title"])
            return "https://youtube.test/" + package["title"]

        restarted.uploader.upload_youtube_short = accepted
        self.assertEqual(retry_missed_uploads(restarted), 2)
        self.assertEqual(sent, [item["run_id"] for item in pending])
        self.assertEqual(retry_missed_uploads(restarted), 0)
        self.assertFalse(any(Path(item["video_path"]).exists() for item in pending))

    def test_interrupted_replay_holds_only_that_file_across_restart(self):
        self.db.set_upload_cooldown(1)
        for _ in range(2):
            self.assertEqual(self.runner.run_once(), 0)
        first, second = self.db.get_retryable_uploads()
        self.expire()

        def lost(path, package, reserve):
            reserve()
            raise ConnectionResetError("connection lost after sending bytes")

        self.upload.side_effect = lost
        self.assertEqual(retry_missed_uploads(self.runner), 0)
        self.upload.assert_called_once()
        self.assertFalse(self.db.is_halted())
        self.assertTrue(Path(first["video_path"]).is_file())
        restarted = PipelineRunner(self.settings)
        self.assertEqual(restarted.db.get_retryable_uploads(), [second])
        restarted.uploader.upload_youtube_short = Mock(return_value="https://youtube.test/ok")
        self.assertEqual(retry_missed_uploads(restarted), 1)
        self.assertEqual(restarted.uploader.upload_youtube_short.call_args.args[0], Path(second["video_path"]))
        self.assertEqual(retry_missed_uploads(restarted), 0)
        self.assertTrue(Path(first["video_path"]).is_file())
        self.assertFalse(Path(second["video_path"]).exists())

    def test_limit_expiring_during_render_preserves_queue_order(self):
        self.db.set_upload_cooldown(1)
        self.runner.run_once()
        self.upload.assert_not_called()
        first = self.db.get_retryable_uploads()[0]["run_id"]
        self.upload.side_effect = ["https://youtube.test/old", "https://youtube.test/new"]
        def expire_during_render(*args):
            self.expire()
            return self.render(*args)
        with patch("main.render_longform", side_effect=expire_during_render):
            self.assertEqual(self.runner.run_once(), 0)
        self.assertEqual(self.upload.call_count, 2)
        self.assertEqual(self.upload.call_args_list[0].args[1]["topic"], first)
        self.assertFalse(self.db.get_retryable_uploads())

    def test_local_preview_never_joins_the_public_queue(self):
        self.runner.skip_upload = True
        self.runner.run_once()
        self.runner.skip_upload = False
        self.assertEqual(retry_missed_uploads(self.runner), 0)
        self.upload.assert_not_called()

    def test_explicit_daily_cap_does_not_override_other_policy_errors(self):
        self.upload.side_effect = RejectedUpload(403, "dailyLimitExceeded")
        self.assertEqual(self.runner.run_once(), 0)
        self.assertFalse(self.db.is_halted())
        self.expire()
        self.upload.side_effect = RejectedUpload(403, "forbidden")
        self.assertEqual(retry_missed_uploads(self.runner), 0)
        self.assertTrue(self.db.is_halted())
        self.assertEqual(retry_missed_uploads(self.runner), 0)
        self.assertEqual(self.upload.call_count, 2)

    def test_worker_generates_during_limit_then_replays_once_before_next_job(self):
        self.db.set_upload_cooldown(1)
        self.runner.run_once()
        with (
            patch("scripts.continuous.get_settings", return_value=self.settings),
            patch("scripts.continuous.os.chdir"),
            patch("scripts.continuous.RotatingFileHandler"),
            patch("scripts.continuous.logging"),
            patch("scripts.continuous.psutil.sensors_battery", return_value=None),
            patch("scripts.continuous.shutil.disk_usage", return_value=SimpleNamespace(free=5 * 1024**3)),
            patch("scripts.continuous.socket.create_connection"),
            patch("scripts.continuous.requests.get") as get,
            patch("scripts.continuous.subprocess") as child,
            patch("scripts.continuous.time.sleep", side_effect=KeyboardInterrupt) as sleep,
        ):
            get.return_value.json.return_value = {"models": [{"name": self.settings.ollama_model}]}
            def launch(cmd, **kwargs):
                if child.run.call_count == 1:
                    self.expire()
                if child.run.call_count >= 3:
                    raise KeyboardInterrupt
                return SimpleNamespace(returncode=1)
            child.run.side_effect = launch
            with self.assertRaises(KeyboardInterrupt):
                continuous.main()
            self.assertEqual([c.args[0][-1] for c in child.run.call_args_list],
                             ["short", "--replay-pending", "longform"])
            sleep.assert_not_called()

    def test_quarantined_manual_verify_rows_do_not_exhaust_upload_queue_cap(self):
        quarantined_mp4 = self.root / "q1.mp4"
        quarantined_mp4.write_bytes(b"video")
        self.db.reserve_episode("q1", {"topic": "q1", "title": "q1", "format": "16:9"})
        self.db.update_episode(
            "q1",
            status="UPLOAD_FAILED",
            video_path=str(quarantined_mp4),
            error_message="youtube failed (ConnectionResetError) Verify publication manually before retrying SHA256 abc",
        )
        self.assertEqual(self.db.count_queued_unuploaded_videos(), 0)

