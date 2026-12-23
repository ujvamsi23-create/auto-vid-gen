"""Offline coverage for long-form frame delivery and encoder failures."""

import errno
import math
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch

from src.longform_renderer import FPS, _align_chapter, _encode_video, _write_frame
from src.media_utils import TimedBeat


class LongformRenderTests(unittest.TestCase):
    def test_rounding_does_not_accumulate_across_chapters(self):
        offset = 0.0
        frame = 0
        for duration in (1.002, 1.006, 1.001, 1.004, 1.002, 1.003):
            beats = [TimedBeat("one", 0, 0.6, 18), TimedBeat("two", 0.6, duration, 13)]
            aligned = _align_chapter(beats, offset, duration, frame)
            self.assertTrue(all(b.frame_count > 0 for b in aligned))
            frame += sum(b.frame_count for b in aligned)
            offset += duration
            self.assertEqual(frame, math.ceil(offset * FPS))
        self.assertLess(frame / FPS - offset, 1 / FPS)

    def test_partial_writes_deliver_each_byte_once(self):
        sink = bytearray()
        def write(data):
            self.assertLessEqual(len(data), 1024 * 1024)
            part = data[:350_000]
            sink.extend(part)
            return len(part)
        pixels = bytes(range(256)) * 24_300
        _write_frame(Mock(write=write), pixels)
        self.assertEqual(sink, pixels)
        with self.assertRaises(BrokenPipeError):
            _write_frame(Mock(write=lambda _: 0), pixels)

    @patch("src.longform_renderer.subprocess.Popen")
    def test_windows_pipe_failure_restarts_video_at_frame_zero(self, popen):
        first, second = MagicMock(), MagicMock()
        first.stdin.write.side_effect = [3, OSError(errno.EINVAL, "Invalid argument")]
        first.wait.return_value = 1
        second.stdin.write.return_value = 3
        second.wait.return_value = 0
        def launch(cmd, **kw):
            proc = first if popen.call_count == 1 else second
            proc.__enter__.return_value = proc
            (kw["cwd"] / cmd[-1]).write_bytes(b"partial" if proc is first else b"complete")
            return proc
        popen.side_effect = launch
        with tempfile.TemporaryDirectory() as folder:
            output = _encode_video(["ffmpeg"], Path(folder), lambda: iter([b"abc", b"def"]), 2)
            self.assertEqual(output.read_bytes(), b"complete")
            self.assertEqual([bytes(c.args[0]) for c in second.stdin.write.call_args_list], [b"abc", b"def"])
            self.assertIn("zerolatency", popen.call_args.args[0])
            self.assertEqual(popen.call_count, 2)

    @patch("src.longform_renderer.subprocess.Popen")
    def test_encoder_diagnostic_preserved_without_retrying_full_disk(self, popen):
        def launch(cmd, **kw):
            kw["stderr"].write(b"No space left on device")
            proc = MagicMock()
            proc.__enter__.return_value = proc
            proc.stdin.write.side_effect = BrokenPipeError(errno.EPIPE, "closed")
            proc.wait.return_value = 1
            return proc
        popen.side_effect = launch
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaisesRegex(RuntimeError, "0/1 frames .*No space left on device"):
                _encode_video(["ffmpeg"], Path(folder), lambda: iter([b"abc"]), 1)
        popen.assert_called_once()

    @patch("src.longform_renderer.subprocess.Popen")
    def test_out_of_memory_retry_is_bounded(self, popen):
        def launch(cmd, **kw):
            kw["stderr"].write(b"Cannot allocate memory")
            proc = MagicMock()
            proc.__enter__.return_value = proc
            proc.stdin.write.return_value = 3
            proc.wait.return_value = 1
            return proc
        popen.side_effect = launch
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaisesRegex(RuntimeError, "pass 2 .*Cannot allocate memory"):
                _encode_video(["ffmpeg"], Path(folder), lambda: iter([b"abc"]), 1)
        self.assertEqual(popen.call_count, 2)
