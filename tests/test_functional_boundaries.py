"""User-facing configuration and lossless preservation boundary scenarios."""
from __future__ import annotations

import copy
import json
import unittest
from pathlib import Path
from types import SimpleNamespace

from src.services.output_contract import verify_output
from src.services.preset_loading import read_preset_params
from src.services.processing_plan import compile_plan


def source_info():
    return {"format": {"duration": "3", "format_name": "matroska,webm"}, "streams": [
        {"index": 0, "codec_type": "video", "codec_name": "hevc", "width": 384, "height": 216,
         "pix_fmt": "yuv420p"},
        {"index": 1, "codec_type": "audio", "codec_name": "aac", "channels": 6, "sample_rate": "48000",
         "tags": {"language": "eng", "title": "Original mix"}, "disposition": {"default": 1, "forced": 0}},
        {"index": 2, "codec_type": "subtitle", "codec_name": "subrip",
         "tags": {"language": "chi", "title": "Chinese"}, "disposition": {"default": 0, "forced": 1}},
    ], "chapters": []}


class ConfigurationBoundaryTests(unittest.TestCase):
    def test_saved_switches_reject_strings_numbers_and_null(self):
        for field in ("keep_subtitles", "keep_attachments", "keep_chapters", "use_gpu_scale"):
            for value in ("false", "true", 0, 1, None):
                with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                    read_preset_params("transcode", json.dumps({"codec": "libx265", field: value}))

    def test_external_subtitle_flags_reject_truthy_strings_and_numbers(self):
        for field in ("is_default", "is_forced"):
            for value in ("false", "true", 0, 1, None):
                with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                    compile_plan("subtitle", {"tracks": [{"path": "sample.srt", field: value}]})

    def test_track_metadata_rejects_non_text_values(self):
        for field in ("language", "track_name"):
            for value in (None, 42, ["eng"], {"code": "eng"}):
                with self.subTest(field=field, value=value):
                    with self.assertRaises(ValueError):
                        compile_plan("subtitle", {"tracks": [{"path": "sample.srt", field: value}]})
                    with self.assertRaises(ValueError):
                        compile_plan("remux", {"track_rules": [{"stream_index": 1, field: value}]})

    def test_per_source_subtitle_overrides_use_the_same_metadata_validation(self):
        source = str(Path("sample.mkv").resolve())
        for field, value in (("is_default", "false"), ("is_forced", 1), ("language", None), ("track_name", [])):
            params = {"subtitle_overrides": {source: [{"path": "sample.srt", field: value}]}}
            with self.subTest(field=field), self.assertRaises(ValueError):
                read_preset_params("remux", json.dumps(params))

    def test_real_booleans_and_unicode_metadata_roundtrip_unchanged(self):
        params = {"keep_subtitles": False, "keep_attachments": True, "keep_chapters": False,
                  "tracks": [{"path": "sample's [1].srt", "language": "zho", "is_default": False,
                              "is_forced": True, "track_name": "\u4e2d\u6587 / Director's cut"}],
                  "track_rules": [{"stream_index": 1, "track_name": "", "language": "en", "keep": True}]}
        original = copy.deepcopy(params)
        self.assertEqual(read_preset_params("remux", json.dumps(params)), original)
        self.assertEqual(params, original)


class OutputPreservationBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.source = source_info()
        self.plan = compile_plan("remux", {})

    def test_unedited_audio_channels_and_sample_rate_cannot_silently_change(self):
        for field, value in (("channels", 2), ("sample_rate", "44100"), ("channels", None), ("sample_rate", None)):
            output = copy.deepcopy(self.source)
            output["streams"][1][field] = value
            with self.subTest(field=field, value=value), self.assertRaisesRegex(ValueError, field):
                verify_output(self.plan, self.source, output)

    def test_unedited_audio_and_subtitle_metadata_cannot_disappear(self):
        for index in (1, 2):
            for field in ("language", "title"):
                output = copy.deepcopy(self.source)
                del output["streams"][index]["tags"][field]
                with self.subTest(index=index, field=field), self.assertRaisesRegex(ValueError, field):
                    verify_output(self.plan, self.source, output)

    def test_matroska_defaults_and_forced_flags_are_preserved_without_edits(self):
        for index in (1, 2):
            for field in ("default", "forced"):
                output = copy.deepcopy(self.source)
                output["streams"][index]["disposition"][field] ^= 1
                with self.subTest(index=index, field=field), self.assertRaisesRegex(ValueError, field):
                    verify_output(self.plan, self.source, output)

    def test_language_aliases_and_numeric_sample_rate_representation_are_equivalent(self):
        output = copy.deepcopy(self.source)
        output["streams"][1]["tags"]["language"] = "en"
        output["streams"][1]["sample_rate"] = 48000
        output["streams"][2]["tags"]["language"] = "zho"
        self.assertEqual(verify_output(self.plan, self.source, output)["status"], "passed")

    def test_requested_aac_stereo_conversion_can_change_audio_layout(self):
        output = copy.deepcopy(self.source)
        output["streams"][1].update(channels=2, sample_rate="44100")
        plan = compile_plan("remux", {"audio_mode": "aac_stereo"})
        self.assertEqual(verify_output(plan, self.source, output)["status"], "passed")

    def test_container_without_default_flags_can_gain_a_matroska_default(self):
        for format_name in ("mpegts", "avi", "flac"):
            source = copy.deepcopy(self.source)
            source["format"]["format_name"] = format_name
            source["streams"][1]["disposition"]["default"] = 0
            output = copy.deepcopy(source)
            output["streams"][1]["disposition"]["default"] = 1
            with self.subTest(format_name=format_name):
                self.assertEqual(verify_output(self.plan, source, output)["status"], "passed")

    def test_absent_source_metadata_does_not_require_invented_values(self):
        source = copy.deepcopy(self.source)
        source["streams"][1].pop("sample_rate")
        source["streams"][1].pop("channels")
        source["streams"][1].pop("tags")
        output = copy.deepcopy(source)
        output["streams"][1]["tags"] = {"language": "und"}
        self.assertEqual(verify_output(self.plan, source, output)["status"], "passed")

    def test_validation_does_not_modify_source_or_output(self):
        source, output = copy.deepcopy(self.source), copy.deepcopy(self.source)
        verify_output(self.plan, source, output)
        self.assertEqual(source, self.source)
        self.assertEqual(output, self.source)


class TrackFlagCommandTests(unittest.TestCase):
    def test_zero_and_forced_flags_are_explicit_and_do_not_mutate_inputs(self):
        from src.processors.planned import track_flags_command
        source = source_info()
        source["streams"][1]["disposition"]["default"] = 0
        original = copy.deepcopy(source)
        cmd = ["ffmpeg", "-i", "source.mkv", "-map", "0", "output.mkv"]
        result = track_flags_command(SimpleNamespace(_source_info=source), cmd)
        self.assertEqual(result, cmd[:-1] + ["-disposition:a:0", "0", "-disposition:s:0", "forced"] + cmd[-1:])
        self.assertEqual(source, original)
        self.assertNotIn("-disposition:a:0", cmd)

    def test_removed_subtitles_do_not_get_output_options(self):
        from src.processors.planned import track_flags_command
        for args in (["-map", "-0:s?"], ["-sn"]):
            result = track_flags_command(SimpleNamespace(_source_info=source_info()), ["ffmpeg", "-i", "in.mkv", *args, "out.mkv"])
            with self.subTest(args=args):
                self.assertIn("-disposition:a:0", result)
                self.assertNotIn("-disposition:s:0", result)

    def test_non_ffmpeg_commands_and_flagless_containers_are_unchanged(self):
        from src.processors.planned import track_flags_command
        source = source_info()
        cmd = ["mkvmerge", "-o", "out.mkv", "in.mkv"]
        self.assertEqual(track_flags_command(SimpleNamespace(_source_info=source), cmd), cmd)
        cmd = ["ffmpeg", "-i", "input", "output"]
        self.assertEqual(track_flags_command(SimpleNamespace(), cmd), cmd)
        for format_name in ("mpegts", "avi", "flac"):
            source["format"]["format_name"] = format_name
            with self.subTest(format_name=format_name):
                self.assertEqual(track_flags_command(SimpleNamespace(_source_info=source), cmd), cmd)


if __name__ == "__main__":
    unittest.main()
