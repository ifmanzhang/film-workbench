import tempfile
import unittest
from pathlib import Path

from src.services.episode_filter import matches_episode, parse_episode_ranges
from src.services.subtitle_finder import episode_number, find_subtitles, find_subtitles_in_folder


class EpisodeFilterTests(unittest.TestCase):
    def test_blank_and_inclusive_ranges(self):
        self.assertEqual(parse_episode_ranges(" \t"), ())
        self.assertEqual(parse_episode_ranges("1-5,8,12"), ((1, 5), (8, 8), (12, 12)))
        ranges = parse_episode_ranges("1-5,8,12")
        for episode in (1, 5, 8, 12):
            self.assertTrue(matches_episode({"path": f"Show.S01E{episode:02}.mkv"}, ranges))
        for episode in (0, 6, 9, 13):
            self.assertFalse(matches_episode({"path": f"Show.S01E{episode:02}.mkv"}, ranges))

    def test_ranges_merge_without_expansion(self):
        self.assertEqual(parse_episode_ranges(" 08，1 - 5,3-7,12,0012 "), ((1, 8), (12, 12)))
        self.assertEqual(parse_episode_ranges("0-9999"), ((0, 9999),))

    def test_malformed_or_excessive_ranges_are_rejected(self):
        for value in ("-1", "1-", "5-1", "1,,2", "1,", ",1", "1;2", "1.5", "1-2-3",
                      "all", "1e3", "10000", "0-10000", "１", "1 " * 129, " " * 257, None):
            with self.subTest(value=value), self.assertRaises(ValueError):
                parse_episode_ranges(value)

    def test_shared_episode_markers_and_non_episode_numbers(self):
        for name, expected in (("Show.S01E02.mkv", 2), ("show.s02e100.mkv", 100),
                               ("Show.1x02.mkv", 2), ("Show.2X100.mkv", 100),
                               ("Show.EP012.mkv", 12), ("episode 8.mkv", 8), ("E00.mkv", 0),
                               ("\u5267\u96c6.\u7b2c02\u96c6.mkv", 2),
                               ("Film.2024.2160p.mkv", None), ("1920x1080.mkv", None),
                               ("Film.16x9.mkv", None), ("S01E10000.mkv", None),
                               ("EP10000.mkv", None), ("file12.mkv", None)):
            with self.subTest(name=name):
                self.assertEqual(episode_number(name), expected)

    def test_filename_is_authoritative_and_directory_is_not_an_episode(self):
        ranges = parse_episode_ranges("8")
        self.assertTrue(matches_episode({"path": "D:/S01E01/Show.S02E08.mkv", "title": "S01E99"}, ranges))
        self.assertFalse(matches_episode({"path": "D:/S01E08/Show.S02E01.mkv", "title": "S01E08"}, ranges))
        self.assertFalse(matches_episode({"path": "D:/S01E08/movie.2024.mkv"}, ranges))
        self.assertTrue(matches_episode({"path": "D:/Media/00001.m2ts", "title": "Show EP08"}, ranges))
        self.assertFalse(matches_episode({}, ranges))
        self.assertTrue(matches_episode({}, ()))

    def test_subtitle_matching_retains_seasons_across_marker_formats(self):
        with tempfile.TemporaryDirectory(prefix="film_episode_match_") as directory:
            root = Path(directory)
            for name in ("Show.1x05.eng.srt", "Show.S01E05.ass", "Show.2x05.eng.srt", "Show.S02E05.ass"):
                (root / name).write_text("test", encoding="utf-8")
            for video in ("Show.S01E05.mkv", "Show.1x05.mkv"):
                expected = {"Show.1x05.eng.srt", "Show.S01E05.ass"}
                for results in (find_subtitles(str(root / video)), find_subtitles_in_folder(str(root / video), str(root))):
                    self.assertEqual({Path(item["path"]).name for item in results}, expected)

    def test_three_digit_episode_is_not_truncated_during_subtitle_matching(self):
        with tempfile.TemporaryDirectory(prefix="film_episode_match_") as directory:
            root = Path(directory)
            for name in ("Show.S01E100.srt", "Show.S01E10.srt", "Show.S01E1000.srt"):
                (root / name).write_text("test", encoding="utf-8")
            results = find_subtitles_in_folder(str(root / "Show.S01E100.mkv"), str(root))
            self.assertEqual([Path(item["path"]).name for item in results], ["Show.S01E100.srt"])
