import codecs
import tempfile
import unittest
from pathlib import Path

from src.services.subtitle_text import decode_text, load_subtitle
from src.services.subtitle_timing import crop_subtitle, parse_timing, retime_subtitle
from src.services.processing_plan import compile_plan


TEXT = "1\n00:00:00,500 --> 00:00:02,500\n\u4e2d\u6587\u5b57\u5e55\n"


class SubtitleTextTests(unittest.TestCase):
    def test_unicode_boms_and_strict_utf8(self):
        for encoding in ("utf-8", "utf-8-sig", "utf-16"):
            self.assertEqual(decode_text(TEXT.encode(encoding))[0], TEXT)
        self.assertEqual(decode_text(codecs.BOM_UTF16_BE + TEXT.encode("utf-16-be"))[0], TEXT)

    def test_legacy_requires_confirmation_and_explicit_selection_is_lossless(self):
        for encoding in ("gb18030", "big5"):
            data = TEXT.encode(encoding)
            with self.assertRaisesRegex(ValueError, "需要确认"):
                decode_text(data)
            self.assertEqual(decode_text(data, encoding), (TEXT, encoding))

    def test_invalid_and_binary_inputs_not_silently_replaced(self):
        for data, encoding in ((b"bad\xff", "utf-8"), (b"hello\x00", "auto"),
                               (TEXT.encode("utf-16-le"), "utf-16"), (TEXT.encode("utf-32"), "auto")):
            with self.subTest(encoding=encoding), self.assertRaises(ValueError):
                decode_text(data, encoding)

    def test_conversion_is_disposable_and_precedes_timing_and_clipping(self):
        with tempfile.TemporaryDirectory(prefix="film_encoding_unit_") as directory:
            root = Path(directory)
            for encoding in ("utf-16", "gb18030", "big5"):
                source, target = root / f"{encoding}.srt", root / f"{encoding}-copy.srt"
                source.write_bytes(TEXT.encode(encoding))
                before = source.read_bytes()
                crop_subtitle(str(source), target, 1, 2, parse_timing({"offset_ms": 1000}), encoding)
                actual = load_subtitle(str(target))
                self.assertEqual(actual.encoding, "utf-8")
                self.assertEqual(actual.subtitles[0].text, "\u4e2d\u6587\u5b57\u5e55")
                self.assertEqual((actual.subtitles[0].start, actual.subtitles[0].end), (500, 2000))
                self.assertEqual(source.read_bytes(), before)
                with self.assertRaisesRegex(ValueError, "覆盖"):
                    retime_subtitle(str(source), source, parse_timing(), encoding)

    def test_plan_rejects_bad_encoding_in_generic_and_per_file_tracks(self):
        for track in ({"path": "a.srt", "encoding": "guess"}, {"path": "a.idx", "encoding": "utf-8"},
                      {"path": "a.srt", "encoding": None}):
            for params in ({"tracks": [track]}, {"subtitle_overrides": {str(Path("a.mkv").resolve()): [track]}}):
                with self.assertRaises(ValueError):
                    compile_plan("subtitle", params)

    def test_ass_styles_survive_encoding_conversion(self):
        import pysubs2
        with tempfile.TemporaryDirectory(prefix="film_encoding_unit_") as directory:
            source, target = Path(directory) / "a.ass", Path(directory) / "out.ass"
            subs = pysubs2.SSAFile()
            subs.styles["Default"].fontname = "Arial"
            subs.append(pysubs2.SSAEvent(start=500, end=2000, text="{\\b1}\u4e2d\u6587"))
            subs.save(str(source), encoding="gb18030")
            retime_subtitle(str(source), target, parse_timing(), "gb18030")
            output = load_subtitle(str(target)).subtitles
            self.assertEqual(output[0].text, subs[0].text)
            self.assertEqual(output.styles["Default"].fontname, "Arial")

    def test_empty_extracted_clip_is_omitted_but_empty_input_requires_attention(self):
        import pysubs2
        with tempfile.TemporaryDirectory(prefix="film_encoding_unit_") as directory:
            path = Path(directory) / "empty.ass"
            pysubs2.SSAFile().save(str(path))
            with self.assertRaisesRegex(ValueError, "没有可读取"):
                load_subtitle(str(path))
            self.assertIsNone(crop_subtitle(str(path), Path(directory) / "clipped.ass", 1, 2))
