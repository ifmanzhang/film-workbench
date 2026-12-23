"""Bounded disc-copy acceptance: no feature-length reads, exports or stress."""
from __future__ import annotations

import copy
import shutil
from dataclasses import asdict
from pathlib import Path

from .support import Unavailable, sha256


def run(a, source):
    from src.services.bluray_inventory import inspect_playlist
    from src.services.mpls_parser import find_playlists
    if source is None:
        a.case("bluray_small.source", lambda: (_ for _ in ()).throw(Unavailable("Provide --bluray-source for bounded disc-copy acceptance")))
        return
    source = source.resolve(strict=True)
    bdmv = source / "BDMV" if (source / "BDMV").is_dir() else source
    assert not a.root.is_relative_to(source)
    playlists = find_playlists(source)
    candidates = [p for p in playlists if 0 < p.duration_sec <= 15 and
                  sum((bdmv / "STREAM" / name).stat().st_size for name in set(p.clip_items)) <= 16 * 1024**2]
    singles = sorted((p for p in candidates if p.clip_count == 1), key=lambda p: p.duration_sec)
    branches = sorted((p for p in candidates if p.clip_count > 1), key=lambda p: p.duration_sec)
    if not singles or not branches:
        a.case("bluray_small.source", lambda: (_ for _ in ()).throw(Unavailable("No single/multi-playitem sample within the 15s/16MiB limits")))
        return
    chosen = [singles[0], branches[0]]
    root = a.root / "disc-copy"
    files = set()
    for playlist in chosen:
        files.add(Path(playlist.playlist_path))
        for name in playlist.clip_items:
            files.add(bdmv / "STREAM" / name)
            clipinfo = bdmv / "CLIPINF" / (Path(name).stem + ".clpi")
            if clipinfo.is_file():
                files.add(clipinfo)
    files.update(path for path in (bdmv / "index.bdmv", bdmv / "MovieObject.bdmv") if path.is_file())
    before = {path: sha256(path) for path in files}

    def copy_source():
        assert sum(p.stat().st_size for p in files) < 34 * 1024**2
        for path in files:
            target = root / "BDMV" / path.relative_to(bdmv)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, target)
        return {"copied_bytes": sum(p.stat().st_size for p in files), "durations": [p.duration_sec for p in chosen]}
    a.case("bluray_small.copy_bounded_playlists", copy_source)

    for playlist in chosen:
        params = {"bdmv_dir": str(root), "selected_playlist": asdict(playlist)}

        def inventory(p=params):
            info, signatures, size = inspect_playlist(p, a.ffprobe, a.tool_status["mkvmerge"])
            assert info["streams"] and float(info["format"]["duration"]) <= 15
            assert all(Path(path).is_relative_to(root) for path in signatures)
            return {"tracks": len(info["streams"]), "source_bytes": size}
        a.case("bluray_small.inventory_" + playlist.name, inventory)

        def remux(p=params, playlist=playlist):
            row, info = a.run_job(a.fixtures["base"], "remux_bluray", p)
            assert abs(float(info["format"]["duration"]) - playlist.duration_sec) < .5
            assert a.frames(Path(row["output_path"]))
            return {"duration": playlist.duration_sec, "playitems": playlist.clip_count, "decoded": True}
        a.case("bluray_small.remux_" + playlist.name, remux)

    def composed():
        params = {"bdmv_dir": str(root), "selected_playlist": asdict(chosen[0]), "keep_chapters": False,
                  "tracks": [{"path": str(a.fixtures["srt"]), "language": "eng", "is_default": True}],
                  "track_rules": [{"stream_index": 0, "track_name": "Source video"}]}
        row, info = a.run_job(a.fixtures["base"], "remux_bluray", params)
        assert not info["chapters"]
        assert info["streams"][0]["tags"]["title"] == "Source video"
        subtitles = [s for s in info["streams"] if s["codec_type"] == "subtitle"]
        assert len(subtitles) == 1 and subtitles[0]["disposition"]["default"]
        assert a.frames(Path(row["output_path"]))
        return {"selected_video_metadata": True, "added_subtitles": True, "chapters_removed": True}
    a.case("bluray_small.composed_tracks_and_subtitles", composed)

    def missing():
        selected = copy.deepcopy(asdict(chosen[0]))
        selected["clip_items"] = ["missing.m2ts"]
        a.run_job(a.fixtures["base"], "remux_bluray", {"bdmv_dir": str(root), "selected_playlist": selected}, expected="error")
        return {"missing_clip_rejected": True}
    a.case("bluray_small.missing_clip_error", missing)

    def unchanged():
        assert all(sha256(path) == digest for path, digest in before.items())
        return {"original_files_unchanged": len(before)}
    a.case("safety.small_disc_originals_unchanged", unchanged)

    from .iso_fixture import run as run_iso
    run_iso(a, root)
