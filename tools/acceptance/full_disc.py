from __future__ import annotations

import json
import shutil
from collections import Counter
from pathlib import Path

from .support import sha256


def track_inventory(data):
    # mkvmerge learns additional AC-3 flags while reading the complete stream.
    aliases = {"AC-3 Dolby Surround EX": "AC-3"}
    return Counter((t["type"], aliases.get(t["codec"], t["codec"]),
                    t.get("properties", {}).get("language") or "und") for t in data["tracks"])


def verify_export(a, playlist, output):
    expected = json.loads(a.command([a.tool_status["mkvmerge"], "-J", playlist.playlist_path], timeout=180).stdout)
    actual = json.loads(a.command([a.tool_status["mkvmerge"], "-J", output]).stdout)
    info = a.probe(output)
    assert track_inventory(actual) == track_inventory(expected), "Track inventory changed"
    chapters = sum(c["num_entries"] for c in expected.get("chapters", []))
    assert len(info["chapters"]) == chapters and chapters > 0
    assert abs(float(info["format"]["duration"]) - playlist.duration_sec) < 1
    return {"output": str(output), "bytes": output.stat().st_size,
            "duration": float(info["format"]["duration"]),
            "chapters": chapters, "tracks": len(info["streams"])}


def run(a, source, playlist_name):
    from src.services.mpls_parser import find_playlists

    source = source.resolve(strict=True)
    assert not a.root.is_relative_to(source), "Output must be separate from source"
    bdmv = source / "BDMV" if (source / "BDMV").is_dir() else source
    candidates = [p for p in find_playlists(source) if p.name == playlist_name]
    assert len(candidates) == 1, "Playlist name must identify exactly one playlist"
    playlist = candidates[0]
    inputs = [bdmv / "STREAM" / clip for clip in set(playlist.clip_items)]
    state = {}

    def snapshot():
        return {str(p.relative_to(source)): (p.stat().st_size, p.stat().st_mtime_ns)
                for p in source.rglob("*") if p.is_file()}

    before = snapshot()
    metadata = {p: sha256(p) for p in (bdmv / "PLAYLIST").glob("*.mpls")}

    def preflight():
        estimate = sum(p.stat().st_size for p in inputs)
        free = shutil.disk_usage(a.root).free
        assert free > estimate * 1.1 + 20_000_000_000, "Insufficient space including safety reserve"
        assert playlist.duration_sec > 3600, "Expected a full-length feature"
        print("Hashing complete input streams before export", flush=True)
        state["input_hashes"] = {str(p): sha256(p) for p in inputs}
        state["expected"] = json.loads(a.command([
            a.tool_status["mkvmerge"], "-J", playlist.playlist_path,
        ], timeout=180).stdout)
        return {"playlist": playlist.name, "duration": playlist.duration_sec,
                "source_bytes": estimate, "free_bytes": free,
                "input_sha256": state["input_hashes"]}

    a.case("full_disc.preflight_and_source_hash", preflight)
    if a.results[-1]["status"] != "passed":
        return

    try:
        def export():
            row, info = a.run_job(a.fixtures["base"], "remux_bluray", {
                "bdmv_dir": str(source), "selected_playlist": playlist,
            }, stem="full-feature", timeout_seconds=7200, progress_interval=30)
            output = Path(row["output_path"])
            state["output"] = output
            state["info"] = info
            return verify_export(a, playlist, output)

        a.case("full_disc.entire_main_feature_remux", export)
        if "output" in state:
            def decode():
                output = state["output"]
                progress = a.root / "full-decode.progress"
                print(f"Decoding all video and audio to end: {output}", flush=True)
                result = a.command([
                    a.ffmpeg, "-hide_banner", "-v", "error", "-xerror",
                    "-hwaccel", "cuda", "-hwaccel_output_format", "cuda",
                    "-i", output, "-map", "0:v:0", "-map", "0:a?",
                    "-progress", progress.as_posix(), "-f", "null", "-",
                ], timeout=7200)
                (a.root / "decode-stderr.log").write_bytes(result.stderr)
                values = dict(line.split("=", 1) for line in progress.read_text().splitlines() if "=" in line)
                assert values["progress"] == "end"
                assert int(values["out_time_us"]) / 1e6 >= playlist.duration_sec - 1
                assert int(values["frame"]) > 100_000, "Full decode did not reach all video frames"
                return {"decoded_frames": int(values["frame"]),
                        "decoded_seconds": int(values["out_time_us"]) / 1e6,
                        "video_and_all_audio_decoded": True, "stderr_bytes": len(result.stderr)}
            a.case("full_disc.complete_video_and_audio_decode", decode)
    finally:
        def unchanged():
            print("Hashing complete input streams after export", flush=True)
            assert snapshot() == before, "Source file attributes changed"
            assert all(sha256(p) == value for p, value in metadata.items())
            assert {str(p): sha256(p) for p in inputs} == state["input_hashes"]
            return {"source_files_unchanged": len(before), "full_input_sha256_unchanged": True}
        a.case("safety.full_disc_source_unchanged", unchanged)
