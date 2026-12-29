"""Validate artwork dispatch without connecting to YouTube."""
from io import BytesIO
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
import uuid

from PIL import Image

from src.config import Settings
from src.db import HistoryDB
from src.thumbnails import ThumbnailQueue, after_publish, public_image


class ArtworkTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.settings = Settings(data_dir=root, db_path=root / "test.db", enable_youtube_upload=True)
        self.db = HistoryDB(self.settings.db_path)
        self.queue = ThumbnailQueue(self.settings)
        self.video = "testvideo12"
        self.url = "https://www.youtube.com/watch?v=" + self.video
        self.run = str(uuid.uuid4())
        self.db.reserve_episode(self.run, dict(topic="Waterways", title="Canal",
                                             format="16:9", chapters=[dict(chapter_title="Gates")]))
        self.db.reserve_episode(str(uuid.uuid4()), dict(topic="A short", title="Short"))
        self.ready = self.queue.root / "ready" / (self.run + ".jpg")
        self.ready.parent.mkdir(parents=True)
        buf = BytesIO()
        Image.new("RGB", (1280,720), "navy").save(buf, format="JPEG")
        self.image = buf.getvalue()
        self.upload = self.enterContext(patch("src.thumbnails.set_thumbnail", return_value={"items":[{}]}))
        self.download = self.enterContext(patch("src.thumbnails.public_image", return_value=self.image))

    def publish(self):
        self.db.update_episode(self.run, status="PUBLISHED", youtube_url=self.url)

    def test_ready_while_rendering_then_set_once_and_preserve_original(self):
        self.assertEqual([j["run"] for j in self.queue.jobs()], [self.run])
        self.ready.write_bytes(self.image)
        self.queue.flush()
        self.upload.assert_not_called()
        self.publish()
        after_publish(self.settings, self.run, Mock())
        self.queue.flush()
        self.upload.assert_called_once_with(self.settings, self.video, self.image)
        self.assertEqual((self.queue.root / "originals" / (self.video + ".jpg")).read_bytes(), self.image)
        self.assertEqual(self.queue.jobs(), [])
        self.assertIn("Verified", self.queue.verify(self.video))

    def test_refusal_keeps_video_published_and_queued_without_tight_retries(self):
        self.publish()
        self.ready.write_bytes(self.image)
        self.upload.side_effect = RuntimeError("HTTP 403, forbidden")
        after_publish(self.settings, self.run, Mock())
        self.queue.flush()
        self.upload.assert_called_once()
        self.assertTrue(self.queue.blocked())
        self.assertEqual(self.queue.jobs()[0]["video"], self.video)
        self.upload.side_effect = None
        self.queue.apply(self.video)
        self.download.assert_called_once()
        self.assertFalse(self.queue.blocked())
        self.assertEqual(self.queue.jobs(), [])

    def test_no_thumbnail_on_failed_job_or_missing_backup(self):
        self.publish()
        self.ready.write_bytes(self.image)
        self.download.side_effect = TimeoutError()
        after_publish(self.settings, self.run, Mock())
        self.upload.assert_not_called()
        self.db.update_episode(self.run, status="FAILED")
        self.assertEqual(self.queue.jobs(), [])

    def test_denial_still_stages_art_for_long_commentary(self):
        self.publish()
        self.db.update_episode(self.run, status="PUBLISHED", package=dict(
            title="Canal", format="16:9", is_clip_farm=True, topic="Locks"))
        (self.queue.root / "permission-denied.txt").write_text("denied")
        with patch("src.thumbnails.generate_open_source_thumbnail") as generate:
            after_publish(self.settings, self.run, Mock())
            generate.assert_called_once()
        self.upload.assert_not_called()

    def test_backup_uses_the_unmodified_public_url(self):
        # A cache-busting query can return 404 for a valid max-resolution image.
        with patch("src.thumbnails.requests.get") as get:
            get.return_value.content = self.image
            public_image(self.video)
            self.assertNotIn("params", get.call_args.kwargs)

    def test_bad_file_is_not_sent(self):
        self.publish()
        self.ready.write_bytes(b"not an image")
        after_publish(self.settings, self.run, Mock())
        self.upload.assert_not_called()
        self.download.assert_not_called()
