"""Exercise Ollama sleep recovery with a simulated clock and no live inference."""

import unittest
from unittest.mock import Mock, patch

import requests

from src.config import Settings
from src.longform_gen import LongformScriptGenerator
from src.script_gen import ScriptGenerator


class OllamaResumeTests(unittest.TestCase):
    def setUp(self):
        settings = Settings(ollama_timeout_sec=360)
        self.log = Mock()
        self.short = ScriptGenerator(settings, Mock(), self.log)
        self.documentary = LongformScriptGenerator(settings, Mock(), self.log)
        self.post = self.enterContext(patch("src.ollama_client.requests.post"))
        self.clock = self.enterContext(patch("src.ollama_client.monotonic"))
        self.reply = Mock()
        self.reply.json.return_value = {"response": '{"text":"ready"}', "done": True}

    def simulate_heartbeats(self, *ticks):
        # Run the first request's heartbeat synchronously, before the HTTP failure.
        threads = self.enterContext(patch("src.ollama_client.threading"))
        threads.Event.return_value.wait.side_effect = [False] * len(ticks) + [True, True]
        threads.Thread.side_effect = lambda target, daemon: Mock(start=target)

    def test_short_timeout_before_first_wake_tick_replays_same_prompt(self):
        self.clock.side_effect = [0, 33531, 33532]
        self.post.side_effect = [requests.ReadTimeout(), self.reply]
        self.assertEqual(self.short._call_ollama("A new short"), '{"text":"ready"}')
        self.assertEqual(self.post.call_count, 2)
        self.assertEqual(*self.post.call_args_list)
        self.assertEqual(self.post.call_args.kwargs["timeout"], 360)
        self.log.warning.assert_called_once()

    def test_chapter_remembers_gap_after_heartbeat_resumes(self):
        self.simulate_heartbeats(15, 33531, 33546)
        self.clock.side_effect = [0, 15, 33531, 33546, 33547, 33548]
        self.post.side_effect = [requests.ConnectionError(), self.reply]
        result = self.documentary._call_ollama_json("Chapter 4", {"type": "object"})
        self.assertEqual(result, {"text": "ready"})
        self.assertEqual(self.post.call_count, 2)
        self.assertEqual(*self.post.call_args_list)
        self.assertEqual(self.post.call_args.kwargs["json"]["prompt"], "Chapter 4")

    def test_normal_six_minute_timeout_uses_existing_retry_policy(self):
        ticks = list(range(15, 360, 15))
        self.simulate_heartbeats(*ticks)
        self.clock.side_effect = [0, *ticks, 360]
        self.post.side_effect = requests.ReadTimeout()
        with self.assertRaises(requests.ReadTimeout):
            self.short._call_ollama("slow but awake")
        self.post.assert_called_once()

    def test_two_interruptions_do_not_loop_forever(self):
        self.clock.side_effect = [0, 480, 481, 960]
        self.post.side_effect = requests.ReadTimeout()
        with self.assertRaises(requests.ReadTimeout):
            self.short._call_ollama("bounded retry")
        self.assertEqual(self.post.call_count, 2)

    def test_success_after_standby_is_never_replayed(self):
        self.simulate_heartbeats(33531)
        self.clock.side_effect = [0, 33531]
        self.post.return_value = self.reply
        self.assertEqual(self.short._call_ollama("completed"), '{"text":"ready"}')
        self.post.assert_called_once()
