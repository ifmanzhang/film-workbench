"""Small real-media checks for explicit episode-to-subtitle selection."""
from pathlib import Path

from .support import sha256


def run(a):
    import pysubs2
    from src.services.preflight import inspect_file
    from src.services.subtitle_params import resolve_subtitle_folder_tracks
    from src.services.subtitle_matching import source_key

    folder = a.root / "subtitle-matching"
    folder.mkdir()
    video = a.fixtures["base"]
    chosen = folder / "OtherShow.S01E01.eng.srt"
    chosen.write_text("1\n00:00:00,500 --> 00:00:02,500\nEXPLICIT CHOICE\n", encoding="utf-8")
    before = sha256(chosen), sha256(video)
    params = {"mode": "soft", "subtitle_folder": str(folder)}

    def blocked():
        item = inspect_file({"id": 1, "path": str(video)}, "subtitle", params, a.ffprobe)
        assert item.errors and any("逐集确认" in e for e in item.errors), item.errors
        return {"wrong_show_blocked_before_queue": True}
    a.case("subtitle_matching.wrong_show_blocked", blocked)

    def explicit():
        selected = {**params, "subtitle_overrides": {source_key(str(video)): [{"path": str(chosen), "language": "eng"}]}}
        item = inspect_file({"id": 1, "path": str(video)}, "subtitle", selected, a.ffprobe,
                            output_root=str(a.root / "matching-output"))
        assert not item.errors, item.errors
        row, info = a.run_job(video, "subtitle", item.params)
        count = sum(s["codec_type"] == "subtitle" for s in info["streams"])
        output = a.command([a.ffmpeg, "-v", "error", "-i", row["output_path"], "-map", f"0:s:{count - 1}", "-f", "srt", "-"])
        cues = pysubs2.SSAFile.from_string(output.stdout.decode("utf-8-sig"), format_="srt")
        assert cues[0].text == "EXPLICIT CHOICE"
        assert sha256(chosen) == before[0] and sha256(video) == before[1]
        return {"confirmed_track_exported": True, "source_unchanged": True}
    a.case("subtitle_matching.confirmed_export", explicit)

    def missing():
        resolved = resolve_subtitle_folder_tracks({**params, "tracks": [{"path": str(chosen)}]}, str(video.with_name("Film.S01E02.mkv")))
        assert resolved["tracks"] == []
        return {"previous_episode_not_reused": True}
    a.case("subtitle_matching.missing_episode_clears_stale_track", missing)
