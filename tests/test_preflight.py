import copy
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from src.services.preflight import inspect_batch, inspect_file, selection_space_ok
from src.services.subprocess_runner import CommandCancelled
from src.services.workflow_templates import workflow_template


class PreflightTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="film_preflight_unit_")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.path = self.root / "Show.S01E01.mkv"
        self.path.write_bytes(b"disposable placeholder")
        self.row = {"id": 1, "path": str(self.path), "title": ""}
        self.info = {"format": {"duration": "30"}, "streams": [
            {"index": 0, "codec_type": "video", "codec_name": "h264", "width": 320, "height": 180},
            {"index": 1, "codec_type": "audio", "codec_name": "aac", "tags": {"language": "eng"}},
        ]}
        self.options = {"output_root": str(self.root / "not-created"), "probe": lambda *a, **kw: copy.deepcopy(self.info),
                        "disk_usage": lambda p: SimpleNamespace(free=1024**3)}

    def inspect(self, operation="remux", params=None, **options):
        return inspect_file(self.row, operation, params or {}, "probe", **{**self.options, **options})

    def test_readonly_snapshot_and_conditional_resize(self):
        params = {"resolution": "1920:-2", "only_downscale": True, "codec": "libx265"}
        item = self.inspect("downsample", params)
        self.assertFalse(item.errors, item.errors)
        self.assertTrue(any("320x180" in text for text in item.changes))
        self.assertIn("_preflight_fingerprint", item.params)
        self.assertNotIn("_job_output", params)
        self.assertFalse((self.root / "not-created").exists())

    def test_no_match_never_reuses_saved_episode_subtitle(self):
        folder = self.root / "subtitles"
        folder.mkdir()
        item = self.inspect("subtitle", {"subtitle_folder": str(folder), "tracks": [{"path": "other-episode.srt"}]})
        self.assertEqual(item.params["tracks"], [])
        self.assertTrue(item.errors)

    def test_unsupported_hdr_and_changed_track_layout_are_blocked(self):
        self.info["streams"][0]["color_transfer"] = "smpte2084"
        self.assertTrue(self.inspect("denoise", {"algo": "bm3d"}).errors)
        self.assertTrue(self.inspect(params={"track_rules": [{"stream_index": 1, "codec_name": "truehd"}]}).errors)

    def test_per_track_calibration_summary_does_not_claim_overridden_global_shift(self):
        path = self.root / "text.srt"
        path.write_text("1\n00:00:01,000 --> 00:00:02,000\nHello\n", encoding="utf-8")
        item = self.inspect("subtitle", {"subtitle_timing": {"offset_ms": 100},
                            "tracks": [{"path": str(path), "timing": {"offset_ms": 500}}]})
        self.assertFalse(item.errors, item.errors)
        self.assertTrue(any("+500" in text for text in item.changes))
        self.assertFalse(any("+100" in text for text in item.changes))

    def test_missing_sources_low_space_and_out_of_range_clip(self):
        self.assertTrue(self.inspect(disk_usage=lambda p: SimpleNamespace(free=1)).errors)
        self.assertTrue(self.inspect(params={"preview_start": 40}).errors)
        self.path.unlink()
        self.assertTrue(self.inspect().errors)

    def test_cancellation_is_not_a_file_error(self):
        with self.assertRaises(CommandCancelled):
            self.inspect(cancel_cb=lambda: True)

    def test_batch_reserves_space_for_selected_files_only(self):
        items = inspect_batch([self.row, self.row], "remux", {}, "probe", **self.options)
        self.assertTrue(items[-1].warnings)
        self.assertTrue(selection_space_ok(items))
        for item in items:
            item.free_bytes = item.estimated_bytes
        self.assertFalse(selection_space_ok(items))
        self.assertTrue(selection_space_ok(items[:1]))

    def test_workflow_templates_are_detached_and_mobile_preserves_master(self):
        first = workflow_template("mobile")
        self.assertEqual(first[2]["audio_mode"], "aac_stereo")
        self.assertTrue(first[2]["only_downscale"])
        first[2]["codec"] = "modified"
        self.assertEqual(workflow_template("mobile")[2]["codec"], "libx265")

    def test_bluray_names_never_use_an_unrelated_media_selection(self):
        from src.services.output_naming import resolve_output_dir, resolve_output_stem
        for params in ({"bdmv_dir": str(self.root / "Movie.2020" / "BDMV")},
                       {"iso_path": str(self.root / "Movie.2020.iso")}):
            self.assertEqual(resolve_output_stem(params, "Unrelated TV"), "Movie.2020")
            directory = Path(resolve_output_dir("remux_bluray", params, str(self.path), "Unrelated TV"))
            self.assertEqual(directory.parent, self.root)
            self.assertTrue(directory.name.startswith("Movie.2020"))
