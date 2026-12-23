from __future__ import annotations

import copy
import unittest

from src.services.processing_plan import compile_plan
from src.services.track_plan import mux_command, resolve_tracks


def source():
    return {"format": {"duration": "3"}, "streams": [
        {"index": 0, "codec_type": "video", "codec_name": "hevc"},
        {"index": 1, "codec_type": "audio", "codec_name": "aac", "tags": {"language": "eng"}, "disposition": {"default": 1}},
        {"index": 2, "codec_type": "audio", "codec_name": "aac", "tags": {"language": "chi"}, "disposition": {"default": 0}},
        {"index": 3, "codec_type": "subtitle", "codec_name": "ass", "tags": {"language": "eng"}}]}


class TrackPlanTests(unittest.TestCase):
    def test_remux_with_only_external_subtitles_uses_composition(self):
        from src.processors.composed import needs_mux
        self.assertTrue(needs_mux(compile_plan("remux", {"tracks": [{"path": "external.srt"}]})))

    def test_cover_art_does_not_substitute_for_retained_main_video(self):
        info = source()
        info["streams"].append({"index": 4, "codec_type": "video", "disposition": {"attached_pic": 1}})
        with self.assertRaisesRegex(ValueError, "Video"):
            resolve_tracks(info, {"track_rules": [{"stream_index": 0, "keep": False}]})

    def test_reorder_remove_and_relabel_are_source_relative(self):
        params = {"track_rules": [
            {"stream_index": 1, "keep": False},
            {"stream_index": 2, "order": 0, "language": "zho", "track_name": "Main", "is_default": True},
            {"stream_index": 3, "is_forced": True}]}
        tracks = resolve_tracks(source(), params)
        self.assertEqual([t["map"] for t in tracks], ["0:v:0", "0:a:1", "0:s:0"])
        self.assertEqual(tracks[1]["tags"], {"language": "zho", "title": "Main"})
        self.assertEqual(tracks[2]["disposition"]["forced"], 1)

    def test_layout_drift_missing_tracks_and_conflicting_defaults_block(self):
        for params in ({"track_rules": [{"stream_index": 8}]},
                       {"track_rules": [{"stream_index": 1, "codec_type": "subtitle"}]},
                       {"track_rules": [{"stream_index": 1, "source_language": "chi"}]},
                       {"track_rules": [{"stream_index": 2, "is_default": True}]},
                       {"default_audio_lang": "jpn"}):
            with self.subTest(params=params), self.assertRaises(ValueError):
                resolve_tracks(source(), params)

    def test_default_language_moves_flag_once_and_does_not_mutate_source(self):
        info = source()
        original = copy.deepcopy(info)
        tracks = resolve_tracks(info, {"default_audio_lang": "zh", "default_subtitle_lang": "none"})
        self.assertEqual([t.get("disposition", {}).get("default") for t in tracks[1:3]], [0, 1])
        self.assertEqual(info, original)

    def test_mux_does_not_reencode_video_and_offsets_added_subtitle(self):
        cmd = mux_command("ffmpeg", "source", "output", source(), {
            "audio_mode": "aac_stereo", "tracks": [{"path": "subtitle.ass"}]}, subtitle_start=2)
        self.assertNotIn("-c:v", cmd)
        self.assertEqual(cmd[cmd.index("-c") + 1], "copy")
        self.assertEqual(cmd[cmd.index("-itsoffset") + 1], "-2")
        self.assertEqual(cmd[cmd.index("-ac:a") + 1], "2")

    def test_track_rule_schema_rejects_ambiguous_values(self):
        for rules in ([{"stream_index": -1}], [{"stream_index": 1, "keep": "false"}],
                      [{"stream_index": 1}, {"stream_index": 1}], [{"stream_index": 1, "order": "first"}]):
            with self.assertRaises(ValueError):
                compile_plan("remux", {"track_rules": rules})

    def test_external_subtitle_is_verified_when_original_subtitles_removed(self):
        from src.services.output_contract import verify_output
        original = source()
        original["streams"][0].update(width=320, height=180)
        params = {"keep_subtitles": False, "tracks": [{"path": "new.ass", "language": "chi", "track_name": "Chinese"}]}
        output = {"format": original["format"], "streams": resolve_tracks(original, params)}
        verify_output(compile_plan("remux", params), original, output)
        output["streams"][-1]["tags"]["title"] = "incorrect"
        with self.assertRaisesRegex(ValueError, "title"):
            verify_output(compile_plan("remux", params), original, output)


if __name__ == "__main__":
    unittest.main()
