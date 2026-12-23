import json
import subprocess
import unittest
from unittest.mock import patch

from src.services.clip_window import keyframe_window, verify_first_frame


class ClipWindowTests(unittest.TestCase):
    def result(self, payload):
        return subprocess.CompletedProcess([], 0, json.dumps(payload).encode(), b"")

    def test_lossless_window_keeps_end_and_includes_starting_keyframe(self):
        with patch("src.services.clip_window.run_command", return_value=self.result({"packets": [{"pts_time": "8", "flags": "K__"}]})) as command:
            self.assertEqual(keyframe_window("sample", "probe", 10, 3), (8, 5))
            self.assertIn("10%+#1", command.call_args.args[0])

    def test_rejects_missing_distant_or_future_keyframe(self):
        for packet in ([], [{"pts_time": "1", "flags": "___"}], [{"pts_time": "12", "flags": "K__"}], [{"pts_time": "-100", "flags": "K__"}]):
            with self.subTest(packet=packet):
                start = 50 if packet and packet[0]["pts_time"] == "-100" else 10
                with patch("src.services.clip_window.run_command", return_value=self.result({"packets": packet})):
                    with self.assertRaises(ValueError):
                        keyframe_window("sample", "probe", start, 3)

    def test_stream_header_alone_cannot_pass_decodability_check(self):
        for frames, valid in (([], False), ([{"width": 192, "height": 108}], True)):
            with patch("src.services.clip_window.run_command", return_value=self.result({"frames": frames})) as command:
                if valid:
                    verify_first_frame("sample", "probe")
                else:
                    with self.assertRaises(ValueError):
                        verify_first_frame("sample", "probe")
                self.assertIn("%+#128", command.call_args.args[0])

    def test_decoding_targets_the_main_video_not_cover_art(self):
        with patch("src.services.clip_window.run_command", return_value=self.result({"frames": [{"width": 192}]})) as command:
            verify_first_frame("sample", "probe", stream_index=2)
            args = command.call_args.args[0]
            self.assertEqual(args[args.index("-select_streams") + 1], "2")
