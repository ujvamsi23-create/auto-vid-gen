"""Exercise screening and encoder recovery without network requests or real uploads."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

from main import PipelineRunner
from scripts import cleanup_storage
from src.catchup import acquire_pipeline_lock
from src.config import Settings
from src.db import HistoryDB
from src.news_scraper import PublicNewsScraper


class DocumentaryRecovery(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.cfg = Settings(base_dir=root, db_path=root / "history.db", data_dir=root, logs_dir=root,
                            output_dir=root, tmp_dir=root, enable_youtube_upload=True,
                            enable_instagram_upload=False, cleanup_video_after_upload=False,
                            alert_webhook_url="")

    def test_retry_encoder_before_single_publication(self):
        with patch("main.setup_logger", return_value=Mock()):
            runner = PipelineRunner(self.cfg, video_format="longform")
        package = dict(title="Locks", topic="Canals", format="16:9", chapters=[{}])
        def generate(run_id):
            runner.db.reserve_episode(run_id, package)
            return package

        attempts = []
        def encode(script, destination, settings):
            attempts.append(destination)
            if len(attempts) == 1:
                raise OSError(22, "Interrupted pipe")
            destination.write_bytes(b"0" * 2048)
            return destination

        runner.longform_gen.generate_longform_package = Mock(side_effect=generate)
        runner.notifier.send = Mock()
        runner.uploader.publish_all = Mock(return_value=Mock(
            quota_or_policy_halt=False, errors=[], youtube_url="test", instagram_url=None))
        with patch("main.render_longform", side_effect=encode), patch("main.time.sleep") as sleep:
            self.assertEqual(runner.run_once(), 0)
        sleep.assert_called_once_with(5.0)
        self.assertEqual(len(attempts), 2)
        self.assertEqual(attempts[0], attempts[1])
        runner.longform_gen.generate_longform_package.assert_called_once()
        runner.uploader.publish_all.assert_called_once_with(attempts[1], package)
        with runner.db._connect() as db:
            self.assertEqual([r[0] for r in db.execute("SELECT status FROM episodes")], ["PUBLISHED"])

    def test_scheduler_skips_cleanup_while_job_is_active(self):
        with patch.object(cleanup_storage, "get_settings", return_value=Mock(
                data_dir=self.cfg.data_dir, tmp_dir=self.cfg.tmp_dir, logs_dir=self.cfg.logs_dir,
                output_dir=self.cfg.output_dir, db_path=self.cfg.db_path, cleanup_video_after_upload=True)), \
                patch.object(cleanup_storage, "setup_logger"), \
                patch.object(cleanup_storage, "cleanup_published_videos") as cleanup:
            with acquire_pipeline_lock(self.cfg.data_dir / "pipeline.lock", wait_sec=0):
                self.assertEqual(cleanup_storage.main(), 0)
                cleanup.assert_not_called()
            self.assertEqual(cleanup_storage.main(), 0)
            cleanup.assert_called_once()

    def test_screen_linked_article_and_summary_then_choose_next_event(self):
        source = PublicNewsScraper(self.cfg, HistoryDB(self.cfg.db_path), Mock())
        def event(name, extract):
            return dict(text="The " + name + " opens.", year=1900, pages=[dict(title=name, extract=extract)])
        def reply(**payload):
            response = Mock()
            response.json.return_value = payload
            return response
        source._http_get = Mock(side_effect=[
            reply(events=[event("railway", "Several people were injured."),
                          event("museum", "A new museum."), event("canal", "A new shipping route.")]),
            reply(extract="The site was attacked."), reply(extract="The lock connects two waterways."),
        ])
        result = source._fetch_wikipedia_history_dossier(set())
        self.assertEqual(result.topic, "1900: The canal opens.")
        self.assertEqual(source._http_get.call_count, 3)

    def test_skip_deferred_topic_without_marking_published(self):
        db = HistoryDB(self.cfg.db_path)
        topic = "1900: First route"
        db.deferred_documentaries({"dossier": {"topic": topic}, "chapters": []})
        source = PublicNewsScraper(self.cfg, db, Mock())
        source._fetch_wikipedia_history_dossier = Mock(return_value=Mock(headline="Canals"))
        source.gather_dossier(prefer_category="history")
        source._fetch_wikipedia_history_dossier.assert_called_once_with({topic})
        self.assertEqual(db.get_recent_topics(), [])
