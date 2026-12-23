import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from scripts.continuous import main, readiness


class ContinuousReadinessTests(unittest.TestCase):
    def test_full_cpu_and_low_memory_do_not_block_generation(self):
        settings = SimpleNamespace(enable_youtube_upload=True, output_dir=".", ollama_model="local")
        db = Mock()
        db.is_halted.return_value = False
        with (
            patch("scripts.continuous.shutil.disk_usage", return_value=SimpleNamespace(free=4 * 1024**3)),
            patch("scripts.continuous.psutil.sensors_battery", return_value=None),
            patch("scripts.continuous.psutil.cpu_percent", return_value=100) as cpu,
            patch("scripts.continuous.psutil.virtual_memory") as memory,
            patch("scripts.continuous.socket.create_connection"),
            patch("scripts.continuous.requests.get") as get,
        ):
            memory.return_value.available = 128 * 1024**2
            get.return_value.json.return_value = {"models": [{"name": "local"}]}
            self.assertEqual(readiness(settings, db), "")
            cpu.assert_not_called()
            memory.assert_not_called()

    def test_next_job_starts_immediately_after_success_or_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            settings = SimpleNamespace(base_dir=root, logs_dir=root, data_dir=root, db_path=root/"test.db")
            with (
                patch("scripts.continuous.get_settings", return_value=settings),
                patch("scripts.continuous.os.chdir"),
                patch("scripts.continuous.logging"),
                patch("scripts.continuous.RotatingFileHandler"),
                patch("scripts.continuous.readiness", side_effect=["", "", "", "low disk space"]),
                patch("scripts.continuous.subprocess") as child,
                patch("scripts.continuous.time.sleep", side_effect=KeyboardInterrupt) as sleep,
            ):
                child.run.side_effect = [Mock(returncode=1), Mock(returncode=0), Mock(returncode=1)]
                with self.assertRaises(KeyboardInterrupt):
                    main()
                self.assertEqual([c.args[0][-1] for c in child.run.call_args_list], ["short", "longform", "short"])
                sleep.assert_called_once_with(60)
