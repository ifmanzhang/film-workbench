import copy
import os
import tempfile
import unittest
from fractions import Fraction
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from src.services.embedded_subtitles import adjustments_for, validate_embedded_params
from src.services.file_fingerprint import InputFingerprintError, ensure_auxiliary_sources_unchanged, fingerprint
from src.services.processing_plan import compile_plan
from src.services.subtitle_timing import parse_timing, timing_for_track


def anchors(*pairs):
    return {"anchors": [{"source_ms": s, "target_ms": t} for s, t in pairs]}


class CalibrationTests(unittest.TestCase):
    def test_one_anchor_and_two_anchor_fraction(self):
        self.assertEqual(parse_timing(anchors((2000, 1500))).offset_ms, -500)
        timing = parse_timing(anchors((1000, 1460), (2000, 2420)))
        self.assertEqual(timing.ratio, Fraction(24, 25))
        self.assertEqual(timing.offset_ms, 500)
        for source, target in ((1001, 900), (33004, 35000)):
            timing = parse_timing(anchors((1001, 900), (33004, 35000)))
            self.assertLessEqual(abs(round(source * timing.ratio) + timing.offset_ms - target), 1)

    def test_invalid_anchors(self):
        for value in ({"anchors": []}, {"anchors": "bad"}, {"anchors": [{}]},
                      anchors((True, 1)), anchors((-1, 0)), anchors((0, 86400000)),
                      anchors((1000, 1000), (1000, 2000)), anchors((0, 1000), (1000, 0)),
                      anchors((0, 0), (1, 1000)), {**anchors((0, 0)), "offset_ms": 0}):
            with self.subTest(value=value), self.assertRaises(ValueError):
                parse_timing(value)

    def test_per_track_override_and_bitmap_guard(self):
        params = {"subtitle_timing": {"offset_ms": 500}}
        self.assertEqual(timing_for_track(params, {}).offset_ms, 500)
        self.assertFalse(timing_for_track(params, {"timing": {}}).active)
        self.assertEqual(timing_for_track(params, {"timing": anchors((0, 250))}).offset_ms, 250)
        with self.assertRaises(ValueError):
            compile_plan("subtitle", {"subtitle_overrides": {str(Path("movie.mkv").resolve()): [
                {"path": "bitmap.sup", "timing": anchors((0, 1))}]}})

    def test_per_file_calibration_is_detached(self):
        from src.services.subtitle_params import resolve_subtitle_folder_tracks
        path = str(Path("source.mkv").resolve())
        track = {"path": str(Path("source.srt").resolve()), "timing": anchors((1000, 500))}
        params = {"subtitle_overrides": {path: [track]}}
        result = resolve_subtitle_folder_tracks(params, path)
        self.assertEqual(result["tracks"], [track])
        result["tracks"][0]["timing"]["anchors"][0]["target_ms"] = 0
        self.assertEqual(track["timing"]["anchors"][0]["target_ms"], 500)

    def test_source_bound_records_and_in_place_guard(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "sample.mkv"
            source.write_bytes(b"synthetic source")
            record = {"stream_index": 1, "codec_name": "ass", "timing": anchors((0, 200)),
                      "source_fingerprint": fingerprint(str(source))}
            params = {"embedded_subtitle_timing": {str(source): [record]}}
            info = {"streams": [{"index": 0, "codec_type": "video"}, {"index": 1, "codec_type": "subtitle", "codec_name": "ass"}]}
            self.assertEqual(adjustments_for(params, str(source), info), [record])
            self.assertEqual(adjustments_for(params, str(source.with_name("other.mkv")), info), [])
            for operation in ("set_default_tracks", "remux_bluray"):
                with self.assertRaises(ValueError):
                    compile_plan(operation, params)
            for changes in ({"keep_subtitles": False}, {"track_rules": [{"stream_index": 1, "keep": False}]}):
                with self.assertRaises(ValueError):
                    adjustments_for({**params, **changes}, str(source), info)
            wrong = copy.deepcopy(info)
            wrong["streams"][1]["codec_name"] = "subrip"
            with self.assertRaises(ValueError):
                adjustments_for(params, str(source), wrong)
            source.write_bytes(b"changed")
            with self.assertRaises(InputFingerprintError):
                adjustments_for(params, str(source), info)

    def test_invalid_embedded_schema(self):
        path = str(Path("sample.mkv").resolve())
        record = {"stream_index": 3, "codec_name": "subrip", "timing": anchors((0, 50)), "source_fingerprint": ["a", "b"]}
        for mapping in ([], {"relative.mkv": []}, {path: [record, record]},
                        {path: [{**record, "codec_name": "hdmv_pgs_subtitle"}]},
                        {path: [{**record, "source_fingerprint": []}]}, {path: [{**record, "stream_index": True}]}):
            with self.subTest(mapping=mapping), self.assertRaises(ValueError):
                validate_embedded_params({"embedded_subtitle_timing": mapping})

    def test_external_calibration_detects_changed_subtitle(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "sample.srt"
            source.write_bytes(b"synthetic subtitle")
            params = {"tracks": [{"path": str(source), "calibration_fingerprint": fingerprint(str(source))}]}
            ensure_auxiliary_sources_unchanged(params)
            source.write_bytes(b"changed")
            with self.assertRaises(InputFingerprintError):
                ensure_auxiliary_sources_unchanged(params)

    def test_crlf_multiline_text_has_no_residual_carriage_returns(self):
        from src.services.subtitle_text import load_subtitle
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "windows.srt"
            path.write_bytes(b"1\r\n00:00:01,000 --> 00:00:02,000\r\nFirst\r\nSecond\r\n\r\n2\r\n00:00:02,000 --> 00:00:03,000\r\nLast\r\n")
            subtitles = load_subtitle(str(path)).subtitles
            self.assertEqual([s.plaintext for s in subtitles], ["First\nSecond", "Last"])


class CalibrationUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PyQt6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def test_editor_preserves_and_resets_settings(self):
        from PyQt6.QtCore import QTime
        from src.ui.dialogs.subtitle_calibration import CalibrationWidget
        original = anchors((1000, 1460), (2000, 2420))
        widget = CalibrationWidget({"timing": original}, {"offset_ms": 99})
        self.addCleanup(widget.close)
        self.assertEqual(widget.value(), original)
        widget.rows[1][1].setTime(QTime(0, 0, 1))
        self.assertFalse(widget.valid)
        widget.mode.setCurrentIndex(widget.mode.findData("inherit"))
        self.assertIsNone(widget.value())
        self.assertIn("+99", widget.summary.text())
        widget.mode.setCurrentIndex(widget.mode.findData("off"))
        self.assertEqual(widget.value(), {})
        self.assertTrue(widget.valid)

    def test_legacy_local_timing_not_lost(self):
        from src.ui.dialogs.subtitle_calibration import CalibrationWidget
        value = {"offset_ms": 10, "fps_in": "24", "fps_out": "25"}
        widget = CalibrationWidget({"timing": value})
        self.addCleanup(widget.close)
        self.assertEqual(widget.value(), value)

    def test_multiline_cue_display_and_full_tooltip(self):
        import pysubs2
        from PyQt6.QtCore import Qt
        from src.ui.dialogs.subtitle_text_dialog import CueModel
        model = CueModel()
        model.replace([pysubs2.SSAEvent(text="First\\NSecond")])
        self.assertEqual(model.data(model.index(0, 2)), "First / Second")
        self.assertEqual(model.data(model.index(0, 2), Qt.ItemDataRole.ToolTipRole), "First\nSecond")

    def test_bitmap_not_editable_and_reset_available(self):
        from src.ui.dialogs.embedded_subtitle_dialog import EmbeddedSubtitleDialog
        from src.ui.dialogs.track_dialog import TrackInventoryWorker
        with patch.object(TrackInventoryWorker, "start"):
            dialog = EmbeddedSubtitleDialog(str(Path("sample.mkv").resolve()), "ffmpeg", {})
        self.addCleanup(dialog.close)
        dialog._loaded({"streams": [{"index": 1, "codec_type": "subtitle", "codec_name": "hdmv_pgs_subtitle"}]})
        self.assertFalse(dialog.edit.isEnabled())
        self.assertIn("没有", dialog.status.text())

    def test_cancelled_extraction_cleans_disposable_directory(self):
        from src.ui.dialogs.subtitle_text_dialog import SubtitleTextWorker
        from src.services.subprocess_runner import CommandCancelled
        original_temp = tempfile.TemporaryDirectory
        with original_temp() as directory:
            root = Path(directory)
            source = root / "sample.mkv"
            source.write_bytes(b"synthetic")
            worker = SubtitleTextWorker(str(source), "utf-8", None, embedded={"stream_index": 1, "codec_name": "subrip"}, ffmpeg="ffmpeg")
            with patch("src.ui.dialogs.subtitle_text_dialog.tempfile.TemporaryDirectory", side_effect=lambda **kw: original_temp(dir=directory, **kw)), \
                 patch("src.services.subprocess_runner.run_command", side_effect=CommandCancelled("cancelled")):
                worker.run()
            self.assertEqual(list(root.iterdir()), [source])
