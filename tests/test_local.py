import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from main import PipelineRunner, Settings
from src.script_gen import _example


class Integration(unittest.TestCase):
    def test_local_status(self):
        with tempfile.TemporaryDirectory() as folder, patch("main.setup_logger"):
            root = Path(folder)
            settings = Settings(data_dir=root, db_path=root/"test.db", output_dir=root,
                                tmp_dir=root, logs_dir=root, renderer="windows",
                                enable_youtube_upload=False, enable_instagram_upload=False)
            runner = PipelineRunner(settings)
            def fixture(uid):
                pkg = dict(topic="Testing networks", title="Count cables")
                runner.db.reserve_episode(uid, pkg)
                return pkg
            def render(pkg, path):
                path.write_bytes(bytes(2048))
                return path
            with patch.object(runner.script_gen, "generate_unique_package", fixture), patch(
                    "src.preview.render", render), patch.object(runner.uploader, "publish_all") as publish:
                self.assertEqual(runner.run_once(), 0)
                publish.assert_not_called()
                with runner.db._connect() as db:
                    self.assertEqual(db.execute("SELECT status FROM episodes").fetchone()[0], "RENDERED_LOCAL")

    def test_diagrams(self):
        from src.preview import draw_example, Image, ImageDraw
        from PIL import ImageFont
        canvas = ImageDraw.Draw(Image.new("RGB", (1080,1920)))
        with patch("src.preview.font", return_value=ImageFont.load_default()):
            for index in range(80):
                self.assertTrue(draw_example(canvas, _example(index), 0.78), _example(index))

