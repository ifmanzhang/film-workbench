from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

from .support import Unavailable, sha256


def run(a, source):
    from src.services.mpls_parser import find_playlists
    from src.services.iso_mounter import mounted_iso, mount_iso, unmount_iso, _mounted_drive_letter, IsoMountError

    if source is None:
        a.case("bluray.source", lambda: (_ for _ in ()).throw(Unavailable("Provide --bluray-source for real-disc acceptance")))
        return
    source = source.resolve(strict=True)
    bdmv = source / "BDMV" if (source / "BDMV").is_dir() else source
    assert source != a.root and not a.root.is_relative_to(source)

    def snapshot():
        return {str(p.relative_to(source)): (p.stat().st_size, p.stat().st_mtime_ns)
                for p in source.rglob("*") if p.is_file()}

    before = snapshot()
    playlists = find_playlists(source)
    metadata_hashes = {Path(p.playlist_path): sha256(Path(p.playlist_path)) for p in playlists}

    def inventory():
        assert playlists, "No readable playlists"
        for playlist in playlists:
            assert all((bdmv / "STREAM" / clip).is_file() for clip in playlist.clip_items)
        result = [{"name": p.name, "duration": p.duration_sec, "clips": p.clip_items} for p in playlists]
        (a.root / "playlists.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
        return {"playlists": len(playlists), "all_referenced_streams_exist": True}
    a.case("bluray.read_real_playlists", inventory)
    small = min((p for p in playlists if p.clip_count == 1 and p.duration_sec > 0), key=lambda p: p.duration_sec)
    branch = min((p for p in playlists if p.clip_count > 1 and p.duration_sec > 0), key=lambda p: p.duration_sec)
    excerpts = [p for p in playlists if 20 < p.duration_sec < 120 and
                any((bdmv / "STREAM" / c).stat().st_size > 2_000_000_000 for c in p.clip_items)]

    def remux(playlist, *, root=source, iso_path=None):
        params = {"bdmv_dir": str(root), "selected_playlist": playlist}
        if iso_path:
            params["iso_path"] = str(iso_path)
        row, info = a.run_job(a.fixtures["base"], "remux_bluray", params)
        output = Path(row["output_path"])
        a.outputs["bluray_" + playlist.name] = output
        assert abs(float(info["format"]["duration"]) - playlist.duration_sec) < 1, "Playlist in/out points not honored"
        a.command([a.ffmpeg, "-v", "error", "-i", output, "-t", "2", "-map", "0:v:0", "-f", "null", "-"], timeout=60)
        return {"playlist": playlist.name, "duration": float(info["format"]["duration"]),
                "bytes": output.stat().st_size, "chapters": len(info["chapters"]),
                "tracks": [{"type": s["codec_type"], "codec": s.get("codec_name"), "language": s.get("tags", {}).get("language")} for s in info["streams"]]}

    a.case("bluray.native_single_clip_remux", lambda: remux(small))
    a.case("bluray.native_multi_playitem_remux", lambda: remux(branch))
    if excerpts:
        excerpt = min(excerpts, key=lambda p: p.duration_sec)
        a.case("bluray.main_stream_authored_excerpt", lambda: remux(excerpt))
        def complex_tracks():
            from .processing import verify_media, streams
            full = a.outputs["bluray_" + excerpt.name]
            sample = a.root / "fixtures/real-hdr-tracks.mkv"
            a.command([a.ffmpeg, "-v", "error", "-n", "-ss", "5", "-i", full,
                       "-t", "3", "-map", "0", "-map_chapters", "-1", "-c", "copy", sample])
            before_info = a.probe(sample)
            assert any(s.get("codec_name") == "truehd" for s in before_info["streams"])
            assert any(s.get("codec_name") == "hdmv_pgs_subtitle" for s in before_info["streams"])
            details = []
            for op, params in (
                ("transcode", {"codec": "hevc_nvenc"}),
                ("downsample", {"codec": "hevc_nvenc", "resolution": "1920:1080", "use_gpu_scale": True}),
            ):
                row, info = a.run_job(sample, op, params)
                details.append(verify_media(a, sample, info, codec="hevc"))
                video = streams(info, "video")[0]
                assert "10" in video["pix_fmt"]
                assert video["color_transfer"] == "smpte2084"
            return {"actual_truehd_and_pgs_preserved": True, "operations": details}
        a.case("bluray.real_hdr_truehd_pgs_processing", complex_tracks)
    else:
        a.case("bluray.main_stream_authored_excerpt", lambda: (_ for _ in ()).throw(Unavailable("Disc has no short playlist referencing the main stream")))

    def cancel():
        playlist = max(playlists, key=lambda p: sum((bdmv / "STREAM" / c).stat().st_size for c in set(p.clip_items)))
        row, _ = a.run_job(a.fixtures["base"], "remux_bluray", {
            "bdmv_dir": str(source), "selected_playlist": playlist,
        }, cancel_on_progress=True, expected="cancelled")
        return {"status": row["status"], "partial_cleaned": True}
    a.case("bluray.cancel_real_remux", cancel)

    image = a.root / "disc-sample.iso"

    def create_iso():
        dependency_dir = Path(__file__).resolve().parents[2] / "artifacts/acceptance-deps"
        # A locally scoped optional dependency; never loaded by the application.
        sys.path.insert(0, str(dependency_dir))
        try:
            import pycdlib
        except ImportError as exc:
            raise Unavailable("pycdlib is required to author the disposable ISO") from exc
        copy_root = a.root / "disc-copy"
        selection = [Path(small.playlist_path), Path(branch.playlist_path)]
        for playlist in (small, branch):
            for clip in set(playlist.clip_items):
                selection.append(bdmv / "STREAM" / clip)
                clpi = bdmv / "CLIPINF" / (Path(clip).stem + ".clpi")
                if clpi.exists():
                    selection.append(clpi)
        selection.extend(p for p in (bdmv / "index.bdmv", bdmv / "MovieObject.bdmv") if p.is_file())
        total = sum(p.stat().st_size for p in set(selection))
        assert total < 1_000_000_000, "ISO fixture unexpectedly exceeds 1 GB"
        for path in set(selection):
            dest = copy_root / "BDMV" / path.relative_to(bdmv)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, dest)
        disc = pycdlib.PyCdlib()
        disc.new(interchange_level=3, joliet=3, udf="2.60", vol_ident="FILM_TEST")
        try:
            for path in sorted((p for p in copy_root.rglob("*") if p.is_dir()), key=lambda p: len(p.parts)):
                rel = "/" + path.relative_to(copy_root).as_posix()
                disc.add_directory(iso_path=rel.upper(), joliet_path=rel, udf_path=rel)
            for index, path in enumerate(sorted(p for p in copy_root.rglob("*") if p.is_file())):
                rel = "/" + path.relative_to(copy_root).as_posix()
                iso_name = "/" + path.parent.relative_to(copy_root).as_posix().upper() + f"/F{index:07}.BIN;1"
                disc.add_file(str(path), iso_path=iso_name, joliet_path=rel, udf_path=rel)
            disc.write(str(image))
        finally:
            disc.close()
        return {"image_bytes": image.stat().st_size, "source_copied_bytes": total, "filesystem": "UDF 2.60 / Joliet"}
    a.case("iso.author_disposable_disc_copy", create_iso)

    if image.exists():
        def own_mount():
            assert _mounted_drive_letter(image) is None
            with mounted_iso(image) as session:
                assert session.owned
                found = find_playlists(session.bdmv_root)
                assert {p.name for p in found} == {small.name, branch.name}
            assert _mounted_drive_letter(image) is None
            return {"read_playlists": True, "own_mount_released": True}
        a.case("iso.mount_read_and_unmount", own_mount)

        def existing_mount():
            drive = mount_iso(image)
            try:
                with mounted_iso(image) as session:
                    assert not session.owned and session.drive_letter == drive
                assert _mounted_drive_letter(image) == drive
            finally:
                unmount_iso(image)
            return {"preexisting_mount_preserved": True}
        a.case("iso.preserve_preexisting_mount", existing_mount)

        def iso_remux():
            result = remux(small, root=a.root / "disc-copy", iso_path=image)
            assert _mounted_drive_letter(image) is None
            return result
        a.case("iso.job_remux_and_release_mount", iso_remux)

    def malformed():
        invalid = a.root / "invalid.iso"
        invalid.write_bytes(b"not an ISO")
        try:
            with mounted_iso(invalid):
                raise AssertionError("Invalid ISO mounted successfully")
        except IsoMountError:
            return {"invalid_image_rejected": True}
    a.case("iso.invalid_image_error", malformed)

    def unchanged():
        assert snapshot() == before, "Real source directory changed"
        assert all(sha256(path) == value for path, value in metadata_hashes.items())
        return {"source_files_unchanged": len(before), "playlist_hashes_unchanged": len(metadata_hashes)}
    a.case("safety.real_bluray_source_unchanged", unchanged)
