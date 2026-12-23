import tempfile
import unittest
from pathlib import Path

import pysubs2

from src.services.subtitle_timing import crop_subtitle, parse_timing, retime_subtitle
from fractions import Fraction


class SubtitleTimingTests(unittest.TestCase):
    def test_decimal_fraction_and_paired_rates(self):
        self.assertEqual(parse_timing({"fps_in": "24000/1001", "fps_out": "25"}).ratio, Fraction(960, 1001))
        self.assertEqual(parse_timing({"fps_in": "23.976", "fps_out": "25"}).ratio, Fraction("23.976") / 25)
        self.assertFalse(parse_timing({"fps_in": "24", "fps_out": "24"}).active)
        for value in ([], {"offset_ms": True}, {"offset_ms": 1.5}, {"offset_ms": 86400001}, {"fps_in": "25"},
                      {"fps_in": "nan", "fps_out": "25"}, {"fps_in": "24/0", "fps_out": "25"},
                      {"fps_in": "0", "fps_out": "25"}, {"fps_in": 24, "fps_out": "25"},
                      {"fps_in": "1001", "fps_out": "25"}, {"ignored": 1}):
            with self.subTest(value=value), self.assertRaises(ValueError):
                parse_timing(value)

    def test_rate_then_offset_then_clip_and_ass_style_preserved(self):
        with tempfile.TemporaryDirectory(prefix="film_subtitle_unit_") as directory:
            source, target = Path(directory) / "source.ass", Path(directory) / "timed.ass"
            subs = pysubs2.SSAFile()
            subs.styles["Default"].fontname = "Arial"
            subs.append(pysubs2.SSAEvent(start=1000, end=3000, text="{\\b1}Timed"))
            subs.save(str(source))
            original = source.read_bytes()
            timing = parse_timing({"fps_in": "24", "fps_out": "25", "offset_ms": 500})
            self.assertEqual(crop_subtitle(str(source), target, 1, 3, timing), str(target))
            actual = pysubs2.load(str(target))
            self.assertEqual((actual[0].start, actual[0].end, actual[0].text), (460, 2380, "{\\b1}Timed"))
            self.assertEqual(actual.styles["Default"].fontname, "Arial")
            self.assertEqual(source.read_bytes(), original)

    def test_negative_offset_drops_expired_events_and_clamps_crossing_cues(self):
        with tempfile.TemporaryDirectory(prefix="film_subtitle_unit_") as directory:
            source, target = Path(directory) / "source.srt", Path(directory) / "timed.srt"
            source.write_text("1\n00:00:00,100 --> 00:00:00,300\nGone\n\n2\n00:00:00,500 --> 00:00:02,000\nKept\n", encoding="utf-8")
            retime_subtitle(str(source), target, parse_timing({"offset_ms": -1000}))
            actual = pysubs2.load(str(target))
            self.assertEqual(len(actual), 1)
            self.assertEqual((actual[0].start, actual[0].end, actual[0].text), (0, 1000, "Kept"))

    def test_noop_bitmap_guard_and_no_source_overwrite(self):
        from src.services.processing_plan import compile_plan
        with tempfile.TemporaryDirectory(prefix="film_subtitle_unit_") as directory:
            source = Path(directory) / "source.srt"
            source.write_text("1\n00:00:00,000 --> 00:00:01,000\nHello\n", encoding="utf-8")
            self.assertEqual(retime_subtitle(str(source), source, parse_timing()), str(source))
            with self.assertRaises(ValueError):
                retime_subtitle(str(source), source, parse_timing({"offset_ms": 10}))
        for params in ({"tracks": [{"path": "bitmap.sup"}]}, {}, {"tracks": []}):
            with self.subTest(params=params), self.assertRaises(ValueError):
                compile_plan("subtitle", {**params, "subtitle_timing": {"offset_ms": 1}})
        self.assertTrue(compile_plan("subtitle", {"subtitle_folder": "subs", "subtitle_timing": {"offset_ms": 1}}))

    def test_fraction_rate_and_webvtt_roundtrip(self):
        with tempfile.TemporaryDirectory(prefix="film_subtitle_unit_") as directory:
            source, target = Path(directory) / "source.vtt", Path(directory) / "timed.vtt"
            source.write_text("WEBVTT\n\n00:00:01.001 --> 00:00:02.002\nTimed\n", encoding="utf-8")
            retime_subtitle(str(source), target, parse_timing({"fps_in": "24000/1001", "fps_out": "24"}))
            event = pysubs2.load(str(target))[0]
            self.assertEqual((event.start, event.end), (1000, 2000))

    def test_empty_after_shift_is_omitted_in_clip_but_rejected_for_burn(self):
        with tempfile.TemporaryDirectory(prefix="film_subtitle_unit_") as directory:
            source, target = Path(directory) / "source.srt", Path(directory) / "timed.srt"
            source.write_text("1\n00:00:00,000 --> 00:00:01,000\nGone\n", encoding="utf-8")
            timing = parse_timing({"offset_ms": -2000})
            self.assertIsNone(crop_subtitle(str(source), target, 0, 3, timing))
            with self.assertRaisesRegex(ValueError, "没有可显示"):
                retime_subtitle(str(source), target, timing)
            self.assertFalse(target.exists())

    def test_burn_transform_failure_removes_owned_copy(self):
        from unittest.mock import patch
        from src.processors import BuildContext, build_processor
        original_mkstemp = tempfile.mkstemp
        with tempfile.TemporaryDirectory(prefix="film_subtitle_unit_") as directory:
            source = Path(directory) / "source.srt"
            source.write_text("1\n00:00:00,000 --> 00:00:01,000\nGone\n", encoding="utf-8")
            processor = build_processor("subtitle", BuildContext("sample.mkv", {
                "mode": "hard", "tracks": [{"path": str(source)}], "subtitle_timing": {"offset_ms": -2000}}))
            with patch("src.processors.subtitle.tempfile.mkstemp", side_effect=lambda **kw: original_mkstemp(dir=directory, **kw)):
                with self.assertRaises(ValueError):
                    processor._prepare_subtitle_copy()
            self.assertIsNone(processor._tmp_sub)
            self.assertEqual(list(Path(directory).iterdir()), [source])

    def test_clip_crossing_event_preserves_source_and_clamps_times(self):
        with tempfile.TemporaryDirectory(prefix="film_subtitle_unit_") as directory:
            source, target = Path(directory) / "source.ass", Path(directory) / "clip.ass"
            subs = pysubs2.SSAFile()
            subs.append(pysubs2.SSAEvent(start=500, end=3000, text="{\\b1}Boundary"))
            subs.save(str(source))
            original = source.read_bytes()
            self.assertEqual(crop_subtitle(str(source), target, 1, 1), str(target))
            actual = pysubs2.load(str(target))
            self.assertEqual((actual[0].start, actual[0].end, actual[0].text), (0, 1000, "{\\b1}Boundary"))
            self.assertEqual(source.read_bytes(), original)
            self.assertIsNone(crop_subtitle(str(source), target, 4, 1))

    def test_full_valid_subtitle_is_not_rewritten(self):
        with tempfile.TemporaryDirectory(prefix="film_subtitle_unit_") as directory:
            source = Path(directory) / "source.srt"
            source.write_text("1\n00:00:00,000 --> 00:00:01,000\nHello\n", encoding="utf-8")
            target = Path(directory) / "copy.srt"
            self.assertEqual(crop_subtitle(str(source), target, 0, 2), str(source))
            self.assertFalse(target.exists())
