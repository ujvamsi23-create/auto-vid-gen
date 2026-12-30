import hashlib
import json
import logging
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from src.clip_farmer import ClipFarmGenerator
from src.config import Settings
from src.creator_clips import next_cut
from src.db import HistoryDB
from src.render_guardrails import editorial_issue


class CreatorClips(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        root = Path(td.name)
        self.settings = Settings(data_dir=root, db_path=root/"history.db", enable_youtube_upload=False)
        self.db = HistoryDB(self.settings.db_path)
        self.library = root/"creator_clips"
        self.approved = self.library/"approved"
        self.approved.mkdir(parents=True)
        (self.library/"movie.webm").write_bytes(b"fixture")
        self.spec = dict(approved=True, rights="public-domain", commercial_edits_without_links=True,
                         evidence="https://example.org/rights", file="movie.webm",
                         sha256=hashlib.sha256(b"fixture").hexdigest(), format="9:16",
                         creator="Original studio", source_title="Silent movie", topic="The runaway hat",
                         title="Where did it go?", description="A gag told with editing.", label="Classic comedy",
                         narration="Look at the hat as the door slowly opens. " * 8,
                         cuts=[[1,7],[12,19],[20,27]])

    def write(self, file="story", **overrides):
        (self.approved/(file+".json")).write_text(json.dumps({**self.spec, **overrides}), encoding="utf8")

    def test_approval_evidence_and_source_integrity(self):
        for change in [dict(approved=False), dict(rights="standard-youtube"), dict(evidence=""),
                       dict(rights="written-permission",evidence="absent.txt"),
                       dict(commercial_edits_without_links=False), dict(sha256="0"*64),
                       dict(cuts=[[0,6],[4,9],[7,12]]), dict(cuts=[[1,7],[8,11],[0,1]]),
                       dict(narration="only a repost"), dict(label="https://example.com/video"),
                       dict(narration=self.spec["narration"]+" background_music_url")]:
            with self.subTest(change=change):
                self.write(**change)
                self.assertIsNone(next_cut(self.settings, self.db, False))
        (self.library/"consent.txt").write_text("test record")
        self.write(rights="written-permission",evidence="consent.txt")
        self.assertIsNotNone(next_cut(self.settings, self.db, False))
        (self.library/"movie.webm").write_bytes(b"another edit")
        self.assertIsNone(next_cut(self.settings, self.db, False))

    def test_popular_approved_source_goes_first_and_is_not_reposted(self):
        self.write("one",views=240)
        self.write("two",views=500,topic="A parcel arrives",title="Paper tricks")
        self.write("three",views=999999,approved=False)
        gen = ClipFarmGenerator(self.settings, self.db, logging.getLogger("test-clips"))
        with patch("src.clip_farmer.generate_ollama", side_effect=AssertionError("unnecessary model call")):
            pkg = gen.generate_package("job","clip_short")
        self.assertEqual(pkg["title"],"Paper tricks")
        self.assertEqual(pkg["mode"],"creator_commentary")
        self.assertEqual(editorial_issue(pkg),"")
        self.assertIsNone(next_cut(self.settings, self.db, False))

    def test_long_and_short_cut_selection_are_separate(self):
        self.write(format="16:9",narration=self.spec["narration"]*4)
        self.assertIsNone(next_cut(self.settings,self.db,False))
        pkg = next_cut(self.settings,self.db,True)
        self.assertEqual(pkg["format"],"16:9")
        self.assertNotIn("#Shorts",pkg["hashtags"])
        self.assertNotIn("http",pkg["description"])
