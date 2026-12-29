"""Exercise the production generator without using the live database, network or uploader."""
import json
import logging
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import requests

from src.config import Settings
from src.db import HistoryDB
from src.longform_gen import LongformScriptGenerator
from src.news_scraper import NewsDossier
from src.safety_filter import SafetyPolicyError


def response(payload, reason="stop"):
    reply = Mock()
    reply.json.return_value = {"done_reason": reason, "response": json.dumps(payload)}
    return reply


def http_error(code):
    return requests.HTTPError(response=Mock(status_code=code))


def body(i):
    return response(dict(narration=f"Water flows through gate {i}.",
                         on_screen_bullets=["Canal", "Lock"], region_label="local"))


class ChapterRecovery(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "test.db"
        self.db = HistoryDB(self.path)
        self.settings = Settings(db_path=self.path, longform_chapters=6,
                                 enable_youtube_upload=False, enable_instagram_upload=False)
        self.gen = LongformScriptGenerator(self.settings, self.db, logging.getLogger("retry-test"))
        self.source = "The large wooden gates along this canal rise in sequence to allow passage"
        self.gen.scraper.gather_dossier = Mock(return_value=NewsDossier(
            "Canal engineering", "Locks", "history", "Fixture", "", "", [self.source]))
        self.outline = response(dict(title="Six gates", description="Water levels", hashtags=["#canal"],
            chapters=[dict(chapter_title=f"Gate {i}", chapter_number=i, focus_angle="Flow")
                      for i in range(1, 7)]))
        self.post = self.enterContext(patch("src.longform_gen.requests.post"))
        self.sleep = self.enterContext(patch("src.longform_gen.time.sleep"))

    def prompts(self):
        return [call.kwargs["json"]["prompt"] for call in self.post.call_args_list
                if "prompt" in call.kwargs["json"]]

    def first_five(self):
        return [self.outline, *(body(i) for i in range(1, 6))]

    def test_http_500_retries_only_six_and_preserves_recap(self):
        self.post.side_effect = self.first_five() + [http_error(500), body(6), Mock()]
        result = self.gen.generate_longform_package("job")
        self.assertEqual(len(self.prompts()), 8)
        for prompt in self.prompts()[-2:]:
            self.assertIn("Chapter 6 of 6", prompt)
            self.assertIn("Water flows through gate 5.", prompt)
        self.sleep.assert_called_once_with(5)
        self.gen.scraper.gather_dossier.assert_called_once()
        self.assertEqual([c["chapter_number"] for c in result["chapters"]], list(range(1, 7)))
        self.assertEqual(self.db.get_recent_topics(), ["Canal engineering"])
        self.assertIsNone(self.gen._load_draft(6, "auto"))

    def test_new_worker_resumes_after_exhausted_retries(self):
        self.post.side_effect = self.first_five() + [requests.Timeout(), http_error(503),
                                                   requests.ConnectionError(), Mock()]
        with self.assertRaises(requests.ConnectionError):
            self.gen.generate_longform_package("first")
        self.assertEqual(len(self.prompts()), 9)
        self.assertEqual(self.db.get_recent_topics(), [])
        self.assertEqual([c.args[0] for c in self.sleep.call_args_list], [5, 10])
        resumed = LongformScriptGenerator(self.settings, HistoryDB(self.path), self.gen.logger)
        resumed.scraper.gather_dossier = Mock(side_effect=AssertionError("repeated research"))
        self.post.reset_mock()
        self.post.side_effect = [body(6), Mock()]
        result = resumed.generate_longform_package("next")
        self.assertEqual(len(self.prompts()), 1)
        self.assertIn("Chapter 6 of 6", self.prompts()[0])
        self.assertEqual(len(result["chapters"]), 6)
        self.assertIsNone(resumed._load_draft(6, "auto"))

    def test_bad_json_and_truncation_keep_previous_chapters(self):
        malformed = Mock()
        malformed.json.return_value = {"response": '{"narration":'}
        self.post.side_effect = self.first_five() + [malformed, response({}, "length"), body(6), Mock()]
        self.gen.generate_longform_package("job")
        self.assertEqual(len(self.prompts()), 9)
        self.assertTrue(all("Chapter 6 of 6" in p for p in self.prompts()[-3:]))

    def test_outline_retry_before_chapter_one(self):
        flat = {"title": "Six gates", "description": "Water levels"}
        for i in range(1, 7):
            flat[f"heading_{i}"] = f"Gate {i}"
            flat[f"focus_{i}"] = f"Flow through gate {i}"
        self.post.side_effect = [response({}, "length"), response(flat),
                                 *(body(i) for i in range(1, 7)), Mock()]
        package = self.gen.generate_longform_package("job")
        calls = [c.kwargs["json"] for c in self.post.call_args_list if "prompt" in c.kwargs["json"]]
        self.assertIn("chapters", calls[0]["format"]["required"])
        self.assertEqual(set(calls[1]["format"]["required"]), set(flat))
        self.assertNotIn("chapters", calls[1]["format"]["properties"])
        self.assertIn("Flow through gate 6", self.prompts()[-1])
        self.assertEqual(package["chapters"][-1]["chapter_title"], "Gate 6")
        self.assertEqual(package["hashtags"], ["#history", "#documentary"])
        self.assertEqual(len(self.prompts()), 8)

    def test_partial_outline_cannot_bypass_review_on_retry(self):
        incomplete = response(dict(title="Six gates", description="Water levels", heading_1="Gate 1"))
        self.post.side_effect = [response({}, "length"), incomplete, incomplete, Mock()]
        with self.assertRaisesRegex(ValueError, "Incomplete documentary outline"):
            self.gen.generate_longform_package("job")
        self.assertEqual(len(self.prompts()), 3)
        self.assertIsNone(self.gen._load_draft(6, "auto"))
        self.assertEqual(self.db.get_recent_topics(), [])

    def test_bad_request_fails_without_retry(self):
        self.post.side_effect = [http_error(400), Mock()]
        with self.assertRaises(requests.HTTPError):
            self.gen.generate_longform_package("job")
        self.sleep.assert_not_called()
        self.assertEqual(len(self.prompts()), 1)

    def test_unsafe_chapter_not_reserved(self):
        copied = response(dict(narration=self.source, region_label="local",
                               on_screen_bullets=["Canal", "Lock"]))
        self.post.side_effect = self.first_five() + [copied, copied, copied, Mock()]
        with self.assertRaises(SafetyPolicyError):
            self.gen.generate_longform_package("job")
        self.assertEqual(self.db.get_recent_topics(), [])
        self.gen.scraper.gather_dossier.assert_called_once()
        self.assertEqual(len(self.gen._load_draft(6, "auto")["chapters"]), 5)

    def test_repeated_review_failure_defers_without_publishing_or_losing_chapters(self):
        rejected = response(dict(narration=self.source, region_label="local",
                                 on_screen_bullets=["Canal", "Lock"]))
        self.post.side_effect = self.first_five() + [rejected, rejected, rejected, Mock()] * 2
        for run in ("first", "second"):
            with self.assertRaises(SafetyPolicyError):
                self.gen.generate_longform_package(run)
        self.assertIsNone(self.gen._load_draft(6, "auto"))
        self.assertEqual(self.db.deferred_documentaries(), {"Canal engineering"})
        self.assertEqual(self.db.get_recent_topics(), [])
        with self.db._connect() as conn:
            value = conn.execute("SELECT value FROM pipeline_state WHERE key='deferred_documentaries_v1'").fetchone()[0]
        self.assertEqual(len(json.loads(value)["Canal engineering"]["draft"]["chapters"]), 5)

    def test_runner_does_not_repeat_the_entire_package(self):
        from main import PipelineRunner
        root = self.path.parent
        settings = Settings(data_dir=root, db_path=self.path, tmp_dir=root, logs_dir=root, output_dir=root,
                            enable_youtube_upload=False, enable_instagram_upload=False, alert_webhook_url="")
        with patch("main.setup_logger", return_value=Mock()):
            runner = PipelineRunner(settings, skip_upload=True, video_format="longform")
        with patch.object(runner.longform_gen, "generate_longform_package",
                          side_effect=requests.Timeout()) as generate, patch("main.render_longform") as render, \
                patch.object(runner.notifier, "send"), patch.object(runner.uploader, "publish_all") as publish:
            self.assertEqual(runner.run_once(), 1)
        generate.assert_called_once()
        render.assert_not_called()
        publish.assert_not_called()

    def test_stale_and_already_reserved_drafts_are_ignored(self):
        self.post.side_effect = self.first_five() + [http_error(400), Mock()]
        with self.assertRaises(requests.HTTPError):
            self.gen.generate_longform_package("first")
        draft = self.gen._load_draft(6, "auto")
        self.gen._save_draft(dict(draft, created=0))
        self.assertIsNone(self.gen._load_draft(6, "auto"))
        self.gen._save_draft(draft)
        self.db.reserve_episode("other", dict(topic="Canal engineering", title="Other"))
        self.assertIsNone(self.gen._load_draft(6, "auto"))
