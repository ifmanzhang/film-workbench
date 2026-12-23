from __future__ import annotations

import copy
import unittest
import json
import subprocess
import tempfile
from pathlib import Path
from unittest.mock import patch

from src.services.output_contract import verify_output
from src.services.processing_plan import bit_depth, colour_kind, compile_plan, normalize_params, quality_args, target_dimensions


def sample(hdr=False):
    return {"format": {"duration": "3"}, "chapters": [{"id": 1}], "streams": [
        {"index": 0, "codec_type": "video", "codec_name": "hevc", "width": 384, "height": 216,
         "pix_fmt": "yuv420p10le" if hdr else "yuv420p", "color_transfer": "smpte2084" if hdr else "bt709",
         "color_primaries": "bt2020" if hdr else "bt709", "color_space": "bt2020nc" if hdr else "bt709"},
        {"index": 1, "codec_type": "audio", "codec_name": "aac", "channels": 2},
        {"index": 2, "codec_type": "subtitle", "codec_name": "subrip"}]}


class ProcessingPlanTests(unittest.TestCase):
    def test_cached_probe_honours_cancellation_and_detaches_results(self):
        from src.services.media_probe import probe_media
        from src.services.subprocess_runner import CommandCancelled
        with tempfile.TemporaryDirectory(prefix="film_probe_unit_") as directory:
            source = Path(directory) / "source.mkv"
            source.touch()
            completed = subprocess.CompletedProcess([], 0, json.dumps(sample()).encode(), b"")
            with patch("src.services.media_probe.run_command", return_value=completed) as command:
                first = probe_media(str(source), "ffprobe-test")
                first["streams"].clear()
                self.assertEqual(len(probe_media(str(source), "ffprobe-test")["streams"]), 3)
                self.assertEqual(command.call_count, 1)
                with self.assertRaises(CommandCancelled):
                    probe_media(str(source), "ffprobe-test", cancel_cb=lambda: True)

    def test_static_hdr_metadata_is_part_of_the_output_contract(self):
        from src.services.hdr_metadata import x265_metadata
        source, output = sample(True), sample(True)
        source["streams"][0]["side_data_list"] = [{"side_data_type": "Content light level metadata",
                                                   "max_content": 1000, "max_average": 400}]
        self.assertEqual(x265_metadata(source["streams"][0]), "max-cll=1000,400")
        with self.assertRaisesRegex(ValueError, "static metadata"):
            verify_output(compile_plan("transcode", {}), source, output)

    def test_snapshot_and_legacy_version_are_detached(self):
        params = {"codec": "libx265", "cq": 22}
        plan = compile_plan("transcode", params)
        params["cq"] = 10
        plan.parameters()["cq"] = 30
        self.assertEqual(plan.parameters()["cq"], 22)
        self.assertNotIn("config_version", normalize_params({}))

    def test_invalid_configuration_is_rejected(self):
        for params in ({"config_version": 99}, {"codec": "invalid"}, {"cq": float("nan")},
                       {"cq": -1}, {"resolution": "0:2"}, {"resolution": "-1:2"},
                       {"resolution": "40000:20000"}, {"tracks": [None]}):
            with self.subTest(params=params), self.assertRaises((ValueError, TypeError)):
                compile_plan("transcode", params)

    def test_clip_bounds_and_non_clip_operations(self):
        for params in ({"preview_duration": 0}, {"preview_duration": 31}, {"preview_start": "1"}):
            with self.assertRaises(ValueError):
                compile_plan("remux", params)
        for operation in ("set_default_tracks", "remux_bluray"):
            with self.assertRaises(ValueError):
                compile_plan(operation, {"preview_start": 0, "preview_duration": 2})

    def test_shared_encoder_quality_distinguishes_quick_mode(self):
        self.assertEqual(quality_args("libx265", 24)[-1], "slow")
        self.assertEqual(quality_args("libx265", 24, quick=True)[-1], "medium")

    def test_supported_composition_has_one_encode_stage(self):
        plan = compile_plan("denoise", {"algo": "hqdn3d", "resolution": "192:-2", "codec": "libx265",
                                         "tracks": [{"path": "sub.ass"}], "default_audio_lang": "eng"})
        self.assertEqual(plan.stages, ("denoise", "resize", "encode", "mux", "validate"))

    def test_auto_size_and_downscale_only(self):
        self.assertEqual(target_dimensions("192:-2", (384, 216)), (192, 108))
        self.assertEqual(target_dimensions("-2:-2", (384, 216)), (384, 216))
        self.assertEqual(target_dimensions("1920:1080", (384, 216), True), (384, 216))

    def test_hdr_denoisers_are_blocked_before_encoding(self):
        info = sample(True)
        for algo in ("hqdn3d", "bm3d", "nlmeans_opencl"):
            self.assertTrue(compile_plan("denoise", {"algo": algo}).source_errors(info))
        self.assertFalse(compile_plan("downsample", {"resolution": "192:108"}).source_errors(info))

    def test_cover_art_cannot_be_mistaken_for_the_video_to_encode(self):
        info = sample()
        info["streams"].insert(0, {"index": 3, "codec_type": "video", "codec_name": "mjpeg", "disposition": {"attached_pic": 1}})
        self.assertTrue(compile_plan("transcode", {}).source_errors(info))
        self.assertFalse(compile_plan("remux", {}).source_errors(info))

    def test_dv_profile_and_operation_guards(self):
        info = sample(True)
        info["streams"][0]["side_data_list"] = [{"side_data_type": "DOVI configuration record", "dv_profile": 8,
                                                 "dv_bl_signal_compatibility_id": 1, "rpu_present_flag": 1}]
        self.assertEqual(colour_kind(info), "dv")
        self.assertFalse(compile_plan("transcode", {}).source_errors(info))
        for params in ({"codec": "av1_nvenc"}, {"hdr_mode": "sdr"}):
            self.assertTrue(compile_plan("transcode", params).source_errors(info))
        info["streams"][0]["side_data_list"][0]["dv_profile"] = 7
        self.assertTrue(compile_plan("transcode", {}).source_errors(info))
        self.assertFalse(compile_plan("remux", {}).source_errors(info))

    def test_bit_depth_formats(self):
        for name, expected in (("yuv420p", 8), ("p010le", 10), ("yuv420p12le", 12)):
            self.assertEqual(bit_depth({"pix_fmt": name}), expected)

    def test_valid_output_contract(self):
        source = sample(True)
        self.assertEqual(verify_output(compile_plan("transcode", {}), source, copy.deepcopy(source))["status"], "passed")

    def test_corrupt_output_properties_are_rejected(self):
        source = sample(True)
        for change in (lambda x: x["streams"].pop(), lambda x: x["format"].update(duration="1"),
                       lambda x: x["streams"][0].update(width=10), lambda x: x["streams"][0].update(pix_fmt="yuv420p"),
                       lambda x: x["streams"][0].update(color_transfer="bt709"), lambda x: x.update(chapters=[])):
            output = copy.deepcopy(source)
            change(output)
            with self.assertRaises(ValueError):
                verify_output(compile_plan("transcode", {}), source, output)

    def test_expected_soft_subtitle_addition(self):
        source, output = sample(), sample()
        output["streams"].append({"codec_type": "subtitle", "codec_name": "ass"})
        plan = compile_plan("transcode", {"tracks": [{"path": "sub.ass"}]})
        self.assertEqual(verify_output(plan, source, output)["tracks"]["subtitle"], 2)


if __name__ == "__main__":
    unittest.main()
