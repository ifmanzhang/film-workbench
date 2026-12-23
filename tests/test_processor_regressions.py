import unittest
from unittest.mock import patch

from src.processors import BuildContext, build_processor
from src.processors.denoise import DenoiseVapourSynth


class ProcessorRegressionTests(unittest.TestCase):
    @patch("src.processors.base.BaseProcessor.find_tool", return_value="ffmpeg")
    def test_video_exports_skip_container_data_tracks(self, _find):
        for operation, params in (
            ("transcode", {"codec": "libx265"}),
            ("transcode", {"codec": "hevc_nvenc"}),
            ("downsample", {"codec": "libx265", "resolution": "192:108"}),
            ("downsample", {"codec": "hevc_nvenc", "resolution": "192:108"}),
            ("denoise", {"algo": "nlmeans_opencl"}),
            ("subtitle", {"mode": "hard", "tracks": [{"path": "sample.srt"}]}),
        ):
            with self.subTest(operation=operation, params=params):
                processor = build_processor(operation, BuildContext("sample.mov", params))
                cmd = processor.build_cmd()
                self.assertIn("-0:d?", cmd)
                self.assertEqual(cmd[cmd.index("-map_chapters") + 1], "0")

    @patch("src.processors.base.BaseProcessor.find_tool", return_value="ffmpeg")
    def test_gpu_downsample_does_not_force_eight_bit_pixels(self, _find):
        processor = build_processor("downsample", BuildContext("hdr.mkv", {
            "codec": "hevc_nvenc", "resolution": "192:108", "use_gpu_scale": True,
        }))
        cmd = processor.build_cmd()
        self.assertEqual(cmd[cmd.index("-vf") + 1], "scale_cuda=192:108")

    def test_opencl_filter_uses_supported_shared_strength(self):
        from src.processors.denoise.ffmpeg import nlmeans_opencl_params
        value = nlmeans_opencl_params({"s": 2.0, "sc": 1.0})
        self.assertIn("s=2.0", value)
        self.assertNotIn("sc=", value)

    def test_bm3d_dual_pass_uses_final_estimation_and_requested_patch(self):
        from src.processors.denoise.ffmpeg import bm3d_final_fc
        value = bm3d_final_fc(sigma=5, block=16, bstep=8)
        self.assertIn("estim=final:ref=1", value)
        self.assertEqual(value.count("block=16:bstep=8"), 2)

    def test_bm3d_factory_uses_vapoursynth(self):
        processor = build_processor("denoise", BuildContext("sample.mkv", {"algo": "bm3d"}))
        self.assertIsInstance(processor, DenoiseVapourSynth)

    def test_unknown_denoise_algorithm_is_rejected(self):
        with self.assertRaises(ValueError):
            build_processor("denoise", BuildContext("sample.mkv", {"algo": "typo"}))

    def test_legacy_nlmeans_keeps_requested_filter(self):
        processor = build_processor("denoise", BuildContext("sample.mkv", {"algo": "nlmeans"}))
        self.assertIn("nlmeans=", processor.denoise_filter)

    @patch("src.processors.base.BaseProcessor.find_tool", return_value="mkvmerge")
    def test_soft_subtitles_preserve_both_true_and_false_flags(self, _find):
        processor = build_processor("subtitle", BuildContext("sample.mkv", {"tracks": [
            {"path": "first.srt", "is_default": False},
            {"path": "second.srt", "is_default": True, "is_forced": True},
        ]}))
        processor._mux_info = {"streams": [{"index": 0, "codec_type": "video"}]}
        cmd = processor.build_cmd()
        self.assertEqual(cmd[cmd.index("-disposition:1") + 1], "0")
        self.assertEqual(cmd[cmd.index("-disposition:2") + 1], "default+forced")

    @patch("src.processors.base.BaseProcessor.find_tool", side_effect=lambda key, name: name)
    def test_ffmpeg_remux_honours_track_and_chapter_exclusions(self, _find):
        processor = build_processor("remux", BuildContext("sample.wmv", {
            "keep_subtitles": False, "keep_attachments": False, "keep_chapters": False,
        }))
        cmd = processor.build_cmd()
        self.assertEqual(cmd[0], "ffmpeg")
        self.assertIn("-0:s?", cmd)
        self.assertIn("-0:t?", cmd)
        self.assertIn("-0:d?", cmd)
        self.assertEqual(cmd[cmd.index("-map_chapters") + 1], "-1")
