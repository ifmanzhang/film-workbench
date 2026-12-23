import copy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from src.services.subtitle_matching import SubtitleIndex, source_key
from src.services.subtitle_params import resolve_subtitle_folder_tracks
from src.services.processing_plan import compile_plan


class SubtitleMatchingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="film_submatch_")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.video = str(self.root / "ShowA.S01E01.mkv")

    def sub(self, name):
        path = self.root / name
        path.write_text("sample", encoding="utf-8")
        return str(path.resolve())

    def test_other_show_never_automatically_selected(self):
        wrong = self.sub("ShowB.S01E01.eng.srt")
        index = SubtitleIndex([wrong])
        self.assertFalse(index.candidates(self.video)[0]["safe"])
        with self.assertRaisesRegex(ValueError, "逐集确认"):
            index.automatic(self.video)
        right = self.sub("ShowA.S01E01.eng.srt")
        self.assertEqual([t["path"] for t in SubtitleIndex([wrong, right]).automatic(self.video)], [right])

    def test_same_language_editions_require_review(self):
        index = SubtitleIndex([self.sub("ShowA.S01E01.eng.srt"), self.sub("ShowA.S01E01.eng.ass")])
        with self.assertRaises(ValueError):
            index.automatic(self.video)

    def test_different_languages_and_seasons(self):
        a = self.sub("ShowA.S01E01.eng.srt")
        b = self.sub("ShowA.S01E01.chi.ass")
        c = self.sub("ShowA.S02E01.eng.srt")
        self.assertEqual({t["path"] for t in SubtitleIndex([a, b, c]).automatic(self.video)}, {a, b})

    def test_explicit_mapping_wins_and_is_frozen(self):
        chosen = self.sub("TranslatedName.S01E01.chi.srt")
        p = {"subtitle_folder": str(self.root), "subtitle_overrides": {self.video: [{"path": chosen, "language": "chi"}]}}
        before = copy.deepcopy(p)
        result = resolve_subtitle_folder_tracks(p, self.video)
        self.assertEqual(result["tracks"], p["subtitle_overrides"][self.video])
        self.assertEqual(p, before)
        result["tracks"][0]["language"] = "eng"
        self.assertEqual(p, before)
        self.assertTrue(result["_subtitles_resolved"])
        with patch.object(SubtitleIndex, "from_folder", side_effect=AssertionError):
            self.assertIs(resolve_subtitle_folder_tracks(result, self.video), result)

    def test_no_match_and_explicit_skip_do_not_use_saved_track(self):
        p = {"subtitle_folder": str(self.root), "tracks": [{"path": "stale.srt"}]}
        self.assertEqual(resolve_subtitle_folder_tracks(p, self.video)["tracks"], [])
        p["subtitle_overrides"] = {source_key(self.video): []}
        self.assertEqual(resolve_subtitle_folder_tracks(p, self.video)["tracks"], [])

    def test_override_validation_and_roundtrip(self):
        p = {"subtitle_overrides": {self.video: [{"path": "chosen.srt", "language": "eng"}]}}
        self.assertEqual(compile_plan("subtitle", p).parameters(), p)
        for value in ([], {"relative.mkv": []}, {self.video: [{}]}, {self.video: [{"path": "a.srt"}] * 2}):
            with self.subTest(value=value), self.assertRaises(ValueError):
                compile_plan("subtitle", {"subtitle_overrides": value})

    def test_cancellation_during_inventory(self):
        self.sub("ShowA.S01E01.srt")
        from src.services.subprocess_runner import CommandCancelled
        with self.assertRaises(CommandCancelled):
            SubtitleIndex.from_folder(str(self.root), cancel_cb=lambda: True)
