"""Tests for autonomous 7B self-learning trainer and OpenGL minimal overlay utilities."""

import json
import logging
import tempfile
import unittest
import wave
from pathlib import Path
from unittest import mock

import numpy as np

from src.config import Settings
from src.db import HistoryDB
from src.media_utils import TimedBeat
from src.self_trainer import distill_curriculum, run_self_training, score_episode
from src.studio_gl import build_minimal_overlay, compute_speech_pulse, default_scene_for_genre


class TestSelfTrainerAndStudio(unittest.TestCase):
    def test_score_episode_rewards_strong_hook_and_penalizes_cliche(self) -> None:
        strong = {
            "topic": "Roman seawater concrete chemistry",
            "title": "Why Roman Harbors Heal Underwater",
            "genre": "history",
            "visual_scene": "kinetic_monolith",
            "camera_motion": "slow_orbit",
            "hashtags": ["#history", "#engineering"],
            "narration": (
                "While modern steel bridges crumble in fifty years, ancient Roman harbors actually heal themselves underwater. "
                "Every crashing wave sparks a crystal reaction locked inside volcanic ash. "
                "For two millennia, seawater fed the stone instead of destroying it. "
                "Modern builders spent decades searching for that forgotten recipe. "
                "Turns out hot lime mixing created glowing self-repairing pockets inside every block. "
                "Would a modern city trust two-thousand-year-old concrete?"
            ),
        }
        weak = {
            "topic": "Generic intro test",
            "title": "Hi",
            "narration": "Welcome back to my channel. Today we are going to talk about something.",
        }
        s_strong = score_episode(strong)
        s_weak = score_episode(weak)
        self.assertGreaterEqual(s_strong["score"], 85.0)
        self.assertLess(s_weak["score"], 50.0)

    def test_distill_curriculum_writes_merged_jsonl(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "training").mkdir()
            (root / "training" / "studio_curriculum.jsonl").write_text(
                json.dumps({"split": "train", "fact": "Seed fact.", "opening": "Seed opening sentence one. Seed sentence two."}) + "\n",
                encoding="utf-8",
            )
            db = HistoryDB(root / "history.db")
            pkg = {
                "topic": "Polynesian ocean swell stick charts",
                "title": "How Bamboo Maps Crossed An Ocean",
                "genre": "history",
                "visual_scene": "ocean_horizon",
                "camera_motion": "flyover",
                "hashtags": ["#ocean", "#navigation"],
                "narration": (
                    "Before compasses existed, Pacific navigators read subtle island wave echoes using woven bamboo grids. "
                    "Each curved shell marked where hidden reefs bent the deep swell. "
                    "They memorized entire archipelagos by lying flat inside canoe hulls to feel the rhythm. "
                    "Modern radar confirms those currents shift exactly where shells sit. "
                    "Could you navigate three thousand miles by memory alone?"
                ),
            }
            db.reserve_episode("run-1", pkg)
            settings = Settings(base_dir=root, data_dir=root, db_path=root / "history.db")
            added = distill_curriculum(settings, db, logging.getLogger("test"), allow_ollama_refine=False)
            self.assertEqual(added, 1)
            merged = (root / "training" / "merged_curriculum.jsonl").read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(merged), 2)

    def test_promotion_gate_records_history(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "training").mkdir()
            (root / "training" / "studio_curriculum.jsonl").write_text(
                json.dumps({"split": "train", "fact": "Seed.", "opening": "Opening one. Opening two."}) + "\n",
                encoding="utf-8",
            )
            (root / "training" / "train_lora.py").write_text("print('ok')", encoding="utf-8")
            db = HistoryDB(root / "history.db")
            settings = Settings(base_dir=root, data_dir=root, db_path=root / "history.db")

            def fake_subproc(cmd, **kwargs):
                if "training.train_lora" in str(cmd):
                    out = root / "lora-7b"
                    out.mkdir(parents=True, exist_ok=True)
                    (out / "report.json").write_text(
                        json.dumps({"examples": 11, "base_test_nll": 6.45, "adapter_test_nll": 6.21}),
                        encoding="utf-8",
                    )
                return mock.Mock(returncode=0, stdout="", stderr="")

            with mock.patch("src.self_trainer.subprocess.run", side_effect=fake_subproc):
                res = run_self_training(settings, db, logging.getLogger("test"), force=True)
            self.assertTrue(res["trained"])
            self.assertTrue(res["promoted"])
            self.assertEqual(res["generation"], 1)
            hist = (root / "lora-7b" / "history.jsonl").read_text(encoding="utf-8").strip()
            self.assertIn('"promoted": true', hist)

    def test_studio_overlay_and_speech_pulse(self) -> None:
        self.assertEqual(default_scene_for_genre("cosmos"), "orbital_cosmos")
        self.assertEqual(default_scene_for_genre("geopolitics"), "ocean_horizon")
        beat = TimedBeat(text="Light bends around gravity", start_sec=0.0, end_sec=1.5, frame_count=45, word_timings=[])
        ov = build_minimal_overlay(
            width=1080,
            height=1920,
            title="Gravity Bends Light",
            beat=beat,
            t_sec=0.5,
            frame_idx=15,
            fps=30,
            accent_hex="#38bdf8",
        )
        self.assertEqual(ov.mode, "RGBA")
        self.assertEqual(ov.size, (1080, 1920))

        with tempfile.TemporaryDirectory() as tmp:
            wav_p = Path(tmp) / "voice.wav"
            samples = (np.sin(np.linspace(0, 40, 24000)) * 12000).astype("<i2")
            with wave.open(str(wav_p), "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(24000)
                wf.writeframes(samples.tobytes())
            pulses = compute_speech_pulse(wav_p, fps=30, total_frames=30)
            self.assertEqual(len(pulses), 30)
            self.assertTrue(all(0.1 <= p <= 1.0 for p in pulses))


if __name__ == "__main__":
    unittest.main()
