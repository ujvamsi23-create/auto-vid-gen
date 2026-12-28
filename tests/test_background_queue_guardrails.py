"""Tests for hidden Windows subprocesses, post-upload-only deletion, and 6-video queue cap."""

import ast
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from main import PipelineRunner
from scripts.continuous import readiness
from src.catchup import retry_missed_uploads, run_startup_catchup
from src.config import Settings
from src.process_utils import hidden_subprocess_kwargs
from src.storage_cleaner import cleanup_published_videos
from src.uploader import PublishReport


class BackgroundSubprocessTests(unittest.TestCase):
    def test_hidden_subprocess_kwargs_windows(self):
        with patch("src.process_utils.os.name", "nt"):
            kwargs = hidden_subprocess_kwargs()
        if hasattr(subprocess, "CREATE_NO_WINDOW"):
            self.assertTrue(kwargs["creationflags"] & subprocess.CREATE_NO_WINDOW)
        self.assertIn("startupinfo", kwargs)

    def test_all_src_subprocess_calls_suppress_windows(self):
        src_dir = Path(__file__).resolve().parent.parent / "src"
        for py_file in sorted(src_dir.glob("*.py")):
            if py_file.name == "process_utils.py":
                continue
            tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                func = node.func
                is_subproc = (
                    isinstance(func, ast.Attribute)
                    and isinstance(func.value, ast.Name)
                    and func.value.id == "subprocess"
                    and func.attr in {"run", "Popen", "call", "check_output"}
                )
                if not is_subproc:
                    continue
                src_segment = ast.get_source_segment(py_file.read_text(encoding="utf-8"), node) or ""
                has_hidden = (
                    "hidden_subprocess_kwargs" in src_segment
                    or "CREATE_NO_WINDOW" in src_segment
                )
                self.assertTrue(
                    has_hidden,
                    f"{py_file.name}:{node.lineno} spawns subprocess.{func.attr} without hidden_subprocess_kwargs/CREATE_NO_WINDOW",
                )


class QueueCapAndDeletionTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.output_dir = self.root / "output"
        self.tmp_dir = self.root / "tmp"
        self.data_dir = self.root / "data"
        self.logs_dir = self.root / "logs"
        self.settings = Settings(
            base_dir=self.root,
            data_dir=self.data_dir,
            logs_dir=self.logs_dir,
            tmp_dir=self.tmp_dir,
            output_dir=self.output_dir,
            db_path=self.data_dir / "history.db",
            renderer="windows",
            enable_youtube_upload=True,
            enable_instagram_upload=False,
            cleanup_video_after_upload=True,
            max_queued_videos=6,
            short_runs_per_day=10,
            longform_runs_per_day=4,
            catchup_max_runs_per_wake=3,
            alert_webhook_url="",
        )
        self.settings.ensure_directories()
        self.enterContext(patch("main.setup_logger"))
        self.enterContext(patch("src.thumbnails.after_publish"))
        self.enterContext(patch("requests.sessions.Session.request", side_effect=AssertionError("Offline test")))
        self.runner = PipelineRunner(self.settings, video_format="short")
        self.db = self.runner.db

    def _seed_queued_video(self, run_id: str, status: str = "QUEUED_UPLOAD") -> Path:
        mp4 = self.output_dir / f"{run_id}.mp4"
        mp4.write_bytes(b"mp4data" * 32)
        pkg = {"topic": f"topic-{run_id}", "title": f"title-{run_id}", "format": "9:16"}
        self.db.reserve_episode(run_id, pkg)
        self.db.update_episode(run_id, status=status, video_path=str(mp4), error_message="queued")
        return mp4

    def test_videos_never_deleted_before_upload_only_after_confirmed_upload(self):
        queued = self._seed_queued_video("q1", "QUEUED_UPLOAD")
        failed = self._seed_queued_video("f1", "UPLOAD_FAILED")
        partial = self._seed_queued_video("p1", "PARTIAL_PUBLISHED")

        stats = cleanup_published_videos(
            db=self.db,
            output_dir=self.output_dir,
            tmp_dir=self.tmp_dir,
            logger=self.runner.logger,
        )
        self.assertEqual(stats.deleted_videos, 0)
        self.assertTrue(queued.is_file())
        self.assertTrue(failed.is_file())
        self.assertTrue(partial.is_file())

        def fake_publish(path, package):
            if path.stem == "f1":
                return PublishReport(errors=["temporary network error"])
            if path.stem == "p1":
                return PublishReport(youtube_url="https://youtube.test/p1", errors=["instagram failed"])
            return PublishReport(youtube_url=f"https://youtube.test/{path.stem}", errors=[])

        self.runner.uploader.publish_all = fake_publish
        completed = retry_missed_uploads(self.runner)
        self.assertEqual(completed, 1)
        self.assertFalse(queued.exists())
        self.assertTrue(failed.is_file())
        self.assertTrue(partial.is_file())

    def test_generation_stops_at_six_unuploaded_videos_while_upload_replay_remains_allowed(self):
        for i in range(6):
            self._seed_queued_video(f"vid-{i}", "QUEUED_UPLOAD" if i < 4 else "UPLOAD_FAILED")

        self.assertEqual(self.db.count_queued_unuploaded_videos(), 6)

        with (
            patch("scripts.continuous.shutil.disk_usage", return_value=SimpleNamespace(free=10 * 1024**3)),
            patch("scripts.continuous.psutil.sensors_battery", return_value=None),
            patch("scripts.continuous.socket.create_connection"),
            patch("scripts.continuous.requests.get") as get,
        ):
            get.return_value.json.return_value = {"models": [{"name": self.settings.ollama_model}]}
            self.assertIn("6/6", readiness(self.settings, self.db, upload_only=False))
            self.assertEqual(readiness(self.settings, self.db, upload_only=True), "")

        with patch.object(self.runner.script_gen, "generate_unique_package") as gen:
            rc = self.runner.run_once()
        self.assertEqual(rc, 0)
        gen.assert_not_called()

        with (
            patch("src.catchup.wait_for_network", return_value=True),
            patch("src.catchup.wait_for_ollama", return_value=True),
            patch("src.catchup.retry_missed_uploads", return_value=0),
        ):
            created_formats = []
            def factory(settings, skip_upload=False, video_format="short"):
                r = PipelineRunner(settings, skip_upload=skip_upload, video_format=video_format)
                r._execute_once = lambda: created_formats.append(video_format) or 0
                return r
            self.assertEqual(run_startup_catchup(self.settings, self.runner.logger, factory), 0)
            self.assertEqual(created_formats, [])

        self.runner.uploader.publish_all = lambda path, pkg: PublishReport(
            youtube_url=f"https://youtube.test/{path.stem}", errors=[]
        )
        # Publishing one of the 6 drops the backlog to 5 and frees capacity for generation.
        self.db.update_episode("vid-1", status="PUBLISHED", youtube_url="https://youtube.test/vid-1")
        cleanup_published_videos(db=self.db, output_dir=self.output_dir, tmp_dir=self.tmp_dir, logger=self.runner.logger)
        self.assertEqual(self.db.count_queued_unuploaded_videos(), 5)
        with (
            patch("scripts.continuous.shutil.disk_usage", return_value=SimpleNamespace(free=10 * 1024**3)),
            patch("scripts.continuous.psutil.sensors_battery", return_value=None),
            patch("scripts.continuous.socket.create_connection"),
            patch("scripts.continuous.requests.get") as get,
        ):
            get.return_value.json.return_value = {"models": [{"name": self.settings.ollama_model}]}
            self.assertEqual(readiness(self.settings, self.db, upload_only=False), "")
