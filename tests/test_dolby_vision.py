import copy
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from src.processors.base import ProcessorCancelled
from src.processors.transcode import Transcode
from src.processors.dolby_vision import (
    VisionTools, _check_supported, configuration, preserve_dolby_vision,
    reject_unmanaged_vision, scaled_active_area, select_frames, verify_timing, preview_encode_command,
)


class DolbyVisionTests(unittest.TestCase):
    def test_configuration_finds_video_not_audio_metadata(self):
        self.assertEqual(configuration({"streams": []}), (None, None))
        video = {"codec_type": "video", "side_data_list": [{"side_data_type": "DOVI configuration record", "dv_profile": 5}]}
        self.assertEqual(configuration({"streams": [{"codec_type": "audio"}, video]})[1]["dv_profile"], 5)

    def test_resize_scales_offsets_without_mutating_input_or_frame_ranges(self):
        source = {"mode": 0, "active_area": {"crop": False, "presets": [
            {"id": 0, "left": 30, "right": 50, "top": 101, "bottom": 101}], "edits": {"0-119": 0}}}
        original = copy.deepcopy(source)
        result = scaled_active_area(source, (1920, 1080), (1280, 720))
        self.assertEqual(result["active_area"]["presets"][0], {"id": 0, "left": 20, "right": 33, "top": 67, "bottom": 67})
        self.assertEqual(source, original)
        self.assertEqual(result["active_area"]["edits"], source["active_area"]["edits"])

    def test_resize_rejects_empty_active_picture(self):
        source = {"active_area": {"presets": [{"left": 50, "right": 50, "top": 0, "bottom": 0}]}}
        with self.assertRaises(ValueError):
            scaled_active_area(source, (100, 100), (50, 50))

    def test_preview_selection_is_inclusive_start_exclusive_end(self):
        self.assertEqual(select_frames([0, 0.1, 0.2, 0.3], 0.1, 0.2), [1, 2])
        with self.assertRaises(ValueError):
            select_frames([0, 0.1], 1, 1)
        with self.assertRaises(ValueError):
            select_frames([0, 0, 0.1])

    def test_variable_frame_timing_allows_only_container_rounding(self):
        verify_timing([0.05, 0.066667, 0.1, 0.15], [0, 0.017, 0.05, 0.1])
        for after in ([0, 0.017, 0.05], [0, 0.017, 0.05, 0.09]):
            with self.assertRaises(RuntimeError):
                verify_timing([0.05, 0.066667, 0.1, 0.15], after)

    def test_preview_video_uses_frame_indices_and_other_tracks_use_bounded_input(self):
        for seek_mode in ("fast", "accurate"):
            owner = Transcode("source.mkv", output_path="out.mkv")
            owner.preview_start, owner.preview_duration, owner.preview_seek_mode = 0.517, 0.6, seek_mode
            original = owner.apply_preview(["ffmpeg", "-i", "source.mkv", "-map", "0", "-map", "-0:d?",
                                            "-map_metadata", "0", "-vf", "scale=1280:720", "out.mkv"])
            cmd = preview_encode_command(original, list(range(32, 68)), 1 / 60 - 0.000333, 0.517, 0.6)
            inputs = [i for i, arg in enumerate(cmd) if arg == "-i"]
            self.assertEqual(len(inputs), 2)
            self.assertGreater(cmd.index("-ss"), inputs[0])
            self.assertLess(cmd.index("-t"), inputs[1])
            self.assertIn("trim=start_frame=32:end_frame=68", cmd[cmd.index("-vf") + 1])
            self.assertTrue(cmd[cmd.index("-vf") + 1].endswith(",scale=1280:720"))
            self.assertEqual([cmd[i + 1] for i, arg in enumerate(cmd) if arg == "-map"],
                             ["0:v:0", "1:a?", "1:s?", "1:t?"])
            self.assertEqual(original[-1], cmd[-1])

    def test_unsupported_vision_never_silently_loses_metadata(self):
        owner = Transcode("source.mkv")
        video = {"codec_type": "video", "codec_name": "hevc"}
        info = {"streams": [video]}
        config = {"dv_profile": 8, "rpu_present_flag": 1, "el_present_flag": 0}
        _check_supported(owner, info, video, config)
        for change in ({"dv_profile": 7}, {"el_present_flag": 1}, {"rpu_present_flag": 0}):
            with self.assertRaises(ValueError):
                _check_supported(owner, info, video, {**config, **change})
        owner.codec = "av1_nvenc"
        with self.assertRaisesRegex(ValueError, "HEVC"):
            _check_supported(owner, info, video, config)
        owner.codec = "hevc_nvenc"
        owner.denoise_filter = "hqdn3d"
        with self.assertRaises(ValueError):
            _check_supported(owner, info, video, config)
        from src.processors.subtitle import HardSubtitleBurn
        with self.assertRaisesRegex(ValueError, "transcode and resize only"):
            _check_supported(HardSubtitleBurn("source.mkv", "sub.srt"), info, video, config)

    @patch.object(VisionTools, "probe", return_value={"streams": []})
    def test_sdr_and_hdr10_do_not_require_dovi_tool(self, _probe):
        with patch.object(VisionTools, "require_dependencies") as deps:
            self.assertFalse(preserve_dolby_vision(Transcode("source.mkv"), []))
        deps.assert_not_called()

    @patch.object(VisionTools, "probe", return_value={"streams": [{"codec_type": "video", "side_data_list": [{"side_data_type": "DOVI configuration record"}]}]})
    def test_vapoursynth_preflight_rejects_unmanaged_colour(self, _probe):
        with self.assertRaises(ValueError):
            reject_unmanaged_vision(Transcode("source.mkv"))

    def test_pipe_producer_failure_is_not_hidden_by_successful_consumer(self):
        owner = Transcode("source.mkv")
        with self.assertRaisesRegex(RuntimeError, "failed"):
            VisionTools(owner).run([sys.executable, "-c", "import sys; sys.stdin.buffer.read()"],
                                  producer=[sys.executable, "-c", "raise SystemExit(2)"])

    def test_cancellation_reaps_both_real_pipe_processes(self):
        owner = Transcode("source.mkv")
        processes = []
        real_popen = subprocess.Popen
        def launch(*args, **kwargs):
            proc = real_popen(*args, **kwargs)
            processes.append(proc)
            return proc
        timer = threading.Timer(0.5, owner.cancel)
        timer.start()
        try:
            with patch("src.processors.dolby_vision.subprocess.Popen", side_effect=launch):
                with self.assertRaises(ProcessorCancelled):
                    VisionTools(owner).run([sys.executable, "-c", "import sys; sys.stdin.buffer.read()"],
                                          producer=[sys.executable, "-c", "import time; time.sleep(30)"])
        finally:
            timer.cancel()
        self.assertEqual(len(processes), 2)
        self.assertTrue(all(p.poll() is not None for p in processes))

    def test_failed_encode_cleans_owned_work_directory(self):
        owner = Transcode("source.mkv")
        video = {"codec_type": "video", "codec_name": "hevc", "side_data_list": [
            {"side_data_type": "DOVI configuration record", "dv_profile": 8, "rpu_present_flag": 1}]}
        with tempfile.TemporaryDirectory() as directory:
            owner.output_path = str(Path(directory) / "out.partial.mkv")
            with (patch.object(VisionTools, "probe", return_value={"streams": [video]}),
                  patch.object(VisionTools, "require_dependencies"),
                  patch.object(VisionTools, "extract_rpu", return_value=2),
                  patch.object(VisionTools, "timestamps", return_value=[0, 0.04]),
                  patch.object(owner, "_run_command", side_effect=RuntimeError("encode failed"))):
                with self.assertRaisesRegex(RuntimeError, "encode failed"):
                    preserve_dolby_vision(owner, ["ffmpeg", owner.output_path])
            self.assertEqual(list(Path(directory).iterdir()), [])
