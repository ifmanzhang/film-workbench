from __future__ import annotations

from pathlib import Path

from .support import sha256


def streams(info, kind):
    return [s for s in info["streams"] if s["codec_type"] == kind]


def verify_media(a, source, info, *, codec=None, dims=None, preserve=True):
    before = a.probe(source)
    duration = float(info["format"]["duration"])
    assert abs(duration - float(before["format"]["duration"])) < 0.3, "Duration changed"
    video = streams(info, "video")
    if codec:
        assert video[0]["codec_name"] == codec, video[0]
    if dims:
        assert (video[0]["width"], video[0]["height"]) == dims, video[0]
    if preserve:
        for kind in ("audio", "subtitle", "attachment"):
            old, new = streams(before, kind), streams(info, kind)
            assert len(old) == len(new), f"{kind} track count changed"
            for expected, actual in zip(old, new):
                for key in ("codec_name", "channels", "sample_rate"):
                    assert expected.get(key) == actual.get(key), f"{kind} {key} changed"
                for key in ("language", "filename", "mimetype"):
                    assert expected.get("tags", {}).get(key) == actual.get("tags", {}).get(key), f"{kind} {key} changed"
                # AVI/FLAC/TS do not represent Matroska default-track flags.
                if source.suffix.lower() in (".mkv", ".mp4", ".mov", ".m4v"):
                    assert expected["disposition"] == actual["disposition"], f"{kind} flags changed"
        assert len(before["chapters"]) == len(info["chapters"]), "Chapters lost"
    return {"duration": duration, "streams": len(info["streams"]), "video_codec": video[0]["codec_name"] if video else None}


def scan_all(a):
    from src.core.scanner import scan_directory, scan_files
    paths = [p for n, p in a.fixtures.items() if n not in ("srt", "ass")]
    ids = scan_files(paths)
    assert len(ids) == len(paths)
    assert scan_files(paths + paths) == ids
    assert set(scan_directory(a.root / "fixtures")) == set(ids)
    for media_id in ids:
        row = a.conn.execute("SELECT * FROM media_files WHERE id=?", (media_id,)).fetchone()
        assert row["duration_sec"] > 0, row["path"]
        assert a.conn.execute("SELECT count(*) FROM media_streams WHERE media_id=?", (media_id,)).fetchone()[0]
    return {"formats": [p.suffix for p in paths], "files": len(ids)}


def run(a):
    a.case("library.scan_all_formats_and_deduplicate", lambda: scan_all(a))
    from .subtitle_timing import run as run_subtitle_timing
    run_subtitle_timing(a)
    from .subtitle_matching import run as run_subtitle_matching
    run_subtitle_matching(a)
    from .subtitle_text import run as run_subtitle_text
    run_subtitle_text(a)
    from .subtitle_calibration import run as run_subtitle_calibration
    run_subtitle_calibration(a)
    base = a.fixtures["base"]
    original_hash = sha256(base)

    def process(name, operation, params, *, source=base, codec=None, dims=None):
        row, info = a.run_job(source, operation, params)
        a.outputs[name] = Path(row["output_path"])
        detail = verify_media(a, source, info, codec=codec, dims=dims)
        if streams(info, "video"):
            assert len(a.frames(Path(row["output_path"]))) > 0, "Output does not decode"
        else:
            a.command([a.ffmpeg, "-v", "error", "-i", row["output_path"], "-f", "null", "-"])
        return detail

    for codec, actual in (("libx265", "hevc"), ("hevc_nvenc", "hevc"), ("av1_nvenc", "av1")):
        name = f"transcode.{codec}"
        a.case(name, lambda c=codec, n=name, v=actual: process(n, "transcode", {"codec": c, "cq": 26}, codec=v))
    for source in ("mp4", "mov", "wmv", "hdr", "silent"):
        a.case(f"transcode.container_{source}", lambda s=source:
               process(f"transcode.{s}", "transcode", {"codec": "hevc_nvenc"}, source=a.fixtures[s], codec="hevc"))
    for source in ("mp4", "base", "silent", "flac", "m2ts", "mov", "avi", "wmv"):
        a.case(f"remux.{source}", lambda s=source: process(f"remux.{s}", "remux", {}, source=a.fixtures[s]))
    for name, resolution, gpu, codec, dims in (
        ("cpu", "192:108", False, "libx265", (192, 108)),
        ("gpu", "192:108", True, "hevc_nvenc", (192, 108)),
        ("auto_height", "192:-2", True, "hevc_nvenc", (192, 108)),
        ("auto_width", "-2:108", False, "libx265", (192, 108)),
        ("auto_both", "-2:-2", True, "hevc_nvenc", (384, 216)),
    ):
        a.case(f"downsample.{name}", lambda n=name, r=resolution, g=gpu, c=codec, d=dims:
               process(f"downsample.{n}", "downsample", {"codec": c, "resolution": r, "use_gpu_scale": g}, dims=d))
    for algo in ("hqdn3d", "nlmeans", "nlmeans_opencl", "bm3d_basic", "bm3d_final", "bm3d", "vbm3d", "knlm_cl", "mvtools"):
        def denoise(algo=algo):
            from src.processors import build_processor, BuildContext
            from src.processors.denoise import DenoiseVapourSynth
            params = {"algo": algo, "codec": "hevc_nvenc", "params": {}}
            processor = build_processor("denoise", BuildContext(str(base), params, 3))
            if algo in ("bm3d", "vbm3d", "knlm_cl", "mvtools"):
                assert isinstance(processor, DenoiseVapourSynth), f"{algo} routed to {type(processor).__name__}"
            if algo == "nlmeans":
                assert "nlmeans=" in " ".join(processor.build_cmd()), "NLMeans silently uses another filter"
            detail = process(f"denoise.{algo}", "denoise", params)
            assert a.frames(a.outputs[f"denoise.{algo}"]) != a.frames(base)
            return detail
        a.case(f"denoise.{algo}", denoise)
    for kind in ("srt", "ass"):
        a.case(f"subtitles.burn_{kind}", lambda k=kind: process(f"subtitles.burn_{k}", "subtitle", {
            "mode": "hard", "codec": "hevc_nvenc", "tracks": [{"path": str(a.fixtures[k])}],
        }))

    def soft():
        row, info = a.run_job(a.fixtures["mp4"], "subtitle", {"mode": "soft", "tracks": [
            {"path": str(a.fixtures["srt"]), "language": "eng", "is_default": False},
            {"path": str(a.fixtures["ass"]), "language": "chi", "is_default": True, "is_forced": True},
        ]})
        subs = streams(info, "subtitle")
        assert len(subs) == 2
        assert [s["tags"]["language"] for s in subs] == ["eng", "chi"]
        assert [s["disposition"]["default"] for s in subs] == [0, 1], "Subtitle default flags ignored"
        assert subs[1]["disposition"]["forced"] == 1, "Subtitle forced flag ignored"
        assert a.frames(Path(row["output_path"])) == a.frames(a.fixtures["mp4"])
        return {"subtitles": 2, "copied_video_unchanged": True}
    a.case("subtitles.soft_flags_and_lossless_video", soft)

    def remux_external():
        row, info = a.run_job(base, "remux", {"keep_subtitles": False,
            "tracks": [{"path": str(a.fixtures["srt"]), "language": "chi", "track_name": "Added"}]})
        subs = streams(info, "subtitle")
        assert len(subs) == 1 and subs[0]["tags"]["title"] == "Added"
        assert a.frames(Path(row["output_path"])) == a.frames(base)
        return {"external_subtitle_added": True, "video_unchanged": True}
    a.case("remux.external_subtitle_without_picture_encode", remux_external)

    def composed(operation, algo=None):
        params = {"codec": "hevc_nvenc", "resolution": "192:108", "tracks": [{
            "path": str(a.fixtures["ass"]), "language": "chi", "track_name": "Added", "is_forced": True}],
            "track_rules": [{"stream_index": 1, "order": 3, "track_name": "English"},
                            {"stream_index": 2, "order": 1, "track_name": "Chinese"}],
            "default_audio_lang": "chi", "default_subtitle_lang": "none", "audio_mode": "aac_stereo"}
        if algo:
            params.update(algo=algo, params={})
        row, info = a.run_job(base, operation, params)
        assert (streams(info, "video")[0]["width"], streams(info, "video")[0]["height"]) == (192, 108)
        assert [s["tags"]["language"] for s in streams(info, "audio")] == ["chi", "eng"]
        assert [s["disposition"]["default"] for s in streams(info, "audio")] == [1, 0]
        assert all(s["codec_name"] == "aac" and s["channels"] == 2 for s in streams(info, "audio"))
        assert len(streams(info, "subtitle")) == 3
        assert streams(info, "subtitle")[-1]["disposition"]["forced"] == 1
        assert len(info["chapters"]) == 2
        assert len(a.frames(Path(row["output_path"]))) == len(a.frames(base))
        return {"one_picture_encode": True, "ordered_audio": True, "added_subtitles": True}
    a.case("composition.resize_tracks_subtitles_defaults", lambda: composed("downsample"))
    for algo in ("hqdn3d", "nlmeans", "nlmeans_opencl", "bm3d_basic", "bm3d_final", "bm3d", "vbm3d", "knlm_cl", "mvtools"):
        a.case(f"composition.denoise_resize.{algo}", lambda v=algo: composed("denoise", v))

    def selected_remux():
        params = {"track_rules": [{"stream_index": 1, "keep": False}, {"stream_index": 3, "keep": False}],
                  "default_audio_lang": "chi", "default_subtitle_lang": "chi"}
        row, info = a.run_job(base, "remux", params)
        assert len(streams(info, "audio")) == len(streams(info, "subtitle")) == 1
        assert a.frames(Path(row["output_path"])) == a.frames(base)
        return {"selected_streams": True, "lossless_video": True}
    a.case("composition.selected_tracks_lossless_remux", selected_remux)

    def clip_composition(operation, params):
        from src.processors import BuildContext, build_processor
        processor = build_processor(operation, BuildContext(str(base), params, 3))
        processor.preview_start, processor.preview_duration = 1.0, 1.0
        processor.preview_seek_mode = "accurate"
        row, info = a.run_job(base, operation, params, processor=processor)
        expected = 1 if processor.processing_plan.reencode else 2
        assert abs(float(info["format"]["duration"]) - expected) < .2
        frames = a.frames(Path(row["output_path"]))
        assert len(frames) == 12 * expected, len(frames)
        subtitle = a.command([a.ffmpeg, "-v", "error", "-i", row["output_path"],
                              "-map", "0:s:0", "-c:s", "copy", "-f", "srt", "-"]).stdout.decode()
        assert "FILM ACCEPTANCE" in subtitle, "Subtitle overlapping the clip start was lost"
        assert f"00:00:0{expected},000" in subtitle, subtitle
        if not processor.processing_plan.reencode:
            assert frames == a.frames(base)[:24]
        return {"duration": expected, "frame_count": len(frames), "keyframe_aligned": expected == 2}
    for op, params in (("denoise", {"algo": "bm3d", "codec": "hevc_nvenc", "resolution": "192:108"}),
                       ("downsample", {"codec": "hevc_nvenc", "resolution": "192:108", "tracks": [{"path": str(a.fixtures["srt"])}]}),
                       ("subtitle", {"mode": "soft", "tracks": [{"path": str(a.fixtures["srt"])}]})):
        a.case("composition.short_clip." + op, lambda o=op, p=params: clip_composition(o, p))

    def audio_clip():
        from src.processors import BuildContext, build_processor
        source = a.fixtures["flac"]
        processor = build_processor("remux", BuildContext(str(source), {}, 3))
        processor.preview_start, processor.preview_duration = 1, 1
        processor.preview_seek_mode = "accurate"
        row, info = a.run_job(source, "remux", {}, processor=processor)
        assert not streams(info, "video") and len(streams(info, "audio")) == 1
        assert abs(float(info["format"]["duration"]) - 1) < .2
        a.command([a.ffmpeg, "-v", "error", "-i", row["output_path"], "-f", "null", "-"])
        return {"audio_only_clip_decoded": True}
    a.case("composition.short_clip.audio_only", audio_clip)

    def remux_exclusions():
        from src.processors import build_processor, BuildContext
        params = {"keep_subtitles": False, "keep_attachments": False, "keep_chapters": False}
        for preview in (False, True):
            processor = build_processor("remux", BuildContext(str(base), params, 3))
            if preview:
                processor.preview_start = 0
                processor.preview_duration = 3
            row, info = a.run_job(base, "remux", params, processor=processor)
            assert not streams(info, "subtitle") and not streams(info, "attachment")
            assert not info["chapters"]
            assert a.frames(Path(row["output_path"])) == a.frames(base)
        return {"mkvmerge_and_ffmpeg_exclusions": True}
    a.case("remux.track_exclusions_and_clip_preview", remux_exclusions)

    def hdr_scale():
        row, info = a.run_job(a.fixtures["hdr"], "downsample", {"resolution": "192:108", "codec": "hevc_nvenc", "use_gpu_scale": True})
        video = streams(info, "video")[0]
        assert "10" in video["pix_fmt"], "GPU downsampling reduced HDR to 8 bit"
        assert video["color_transfer"] == "smpte2084" and video["color_primaries"] == "bt2020"
        return {"pixel_format": video["pix_fmt"], "transfer": video["color_transfer"]}
    a.case("downsample.preserve_hdr10_signal", hdr_scale)

    def hdr_metadata(codec, scale):
        from src.services.hdr_metadata import static_metadata
        from src.services.media_probe import probe_media
        from src.services.processing_plan import video_stream
        params = {"codec": codec, **({"resolution": "192:108"} if scale else {})}
        row, _ = a.run_job(a.fixtures["hdr"], "downsample" if scale else "transcode", params)
        before = probe_media(str(a.fixtures["hdr"]), a.ffprobe)
        after = probe_media(row["output_path"], a.ffprobe)
        expected = static_metadata(video_stream(before))
        assert len(expected) == 2, expected
        assert static_metadata(video_stream(after)) == expected
        return {"mastering_display_and_light_levels_preserved": True}
    for codec in ("libx265", "hevc_nvenc", "av1_nvenc"):
        for scale in (False, True):
            a.case(f"hdr10.static_metadata.{codec}.{'resize' if scale else 'encode'}",
                   lambda c=codec, s=scale: hdr_metadata(c, s))

    def sdr_copy(codec):
        from src.services.hdr_metadata import static_metadata
        from src.services.media_probe import probe_media
        from src.services.processing_plan import video_stream
        row, _ = a.run_job(a.fixtures["hdr"], "downsample", {
            "codec": codec, "hdr_mode": "sdr", "resolution": "192:108"})
        info = probe_media(row["output_path"], a.ffprobe)
        video = video_stream(info)
        assert video["color_transfer"] == "bt709" and video["color_primaries"] == "bt709"
        assert not static_metadata(video)
        assert a.frames(Path(row["output_path"]))
        return {"bt709_tonemapped_copy": True, "master_retained": True}
    for codec in ("libx265", "hevc_nvenc"):
        a.case(f"hdr10.sdr_copy.{codec}", lambda c=codec: sdr_copy(c))

    def defaults():
        from src.core.database import get_streams_for_media
        from src.services.default_track_flags import resolve_default_track_flags
        path = a.copy_fixture("base", "default-tracks.mkv")
        media_id = a.import_media(path)
        params = resolve_default_track_flags({"default_audio_lang": "chi", "default_subtitle_lang": "none"}, get_streams_for_media(a.conn, media_id))
        before = a.frames(path)
        row, info = a.run_job(path, "set_default_tracks", params)
        assert Path(row["output_path"]) == path
        assert [s["disposition"]["default"] for s in streams(info, "audio")] == [0, 1]
        assert [s["disposition"]["default"] for s in streams(info, "subtitle")] == [0, 0]
        db_streams = get_streams_for_media(a.conn, media_id)
        assert [s["is_default"] for s in db_streams if s["stream_type"] == "audio"] == [0, 1]
        assert before == a.frames(path), "In-place edit modified decoded video"
        return {"database_synced": True, "copied_video_unchanged": True}
    a.case("default_tracks.in_place_and_db_sync", defaults)

    def cancel():
        row, _ = a.run_job(base, "transcode", {"codec": "libx265"}, expected="cancelled", cancel_on_progress=True)
        return {"status": row["status"], "partial_cleaned": True}
    a.case("queue.cancel_running_real_encoder", cancel)

    def transient_progress_lock():
        from src.core.database import get_connection
        from src.processors.transcode import Transcode

        class ContendedTranscode(Transcode):
            exercised = False

            def run(self, progress_cb=None, log_cb=None):
                def progress(percent):
                    if not self.exercised:
                        blocker = get_connection(a.db)
                        try:
                            blocker.execute("BEGIN IMMEDIATE")
                            self.exercised = True
                            progress_cb(percent)
                        finally:
                            blocker.rollback()
                            blocker.close()
                    else:
                        progress_cb(percent)
                super().run(progress_cb=progress, log_cb=log_cb)

        processor = ContendedTranscode(str(base), codec="libx265", duration_sec=3)
        row, info = a.run_job(base, "transcode", {"codec": "libx265"}, processor=processor)
        assert processor.exercised
        verify_media(a, base, info, codec="hevc")
        assert len(a.frames(Path(row["output_path"]))) == len(a.frames(base))
        return {"real_encoder_survived_progress_write_lock": True, "status": row["status"]}
    a.case("queue.transient_progress_lock_real_encoder", transient_progress_lock)

    def failure():
        broken = a.root / "fixtures/broken.mkv"
        broken.write_bytes(b"invalid matroska")
        row, _ = a.run_job(broken, "transcode", {"codec": "libx265"}, expected="error")
        return {"status": row["status"], "partial_cleaned": True}
    a.case("queue.invalid_media_error", failure)

    def collisions():
        first, _ = a.run_job(base, "remux", {}, stem="same-name")
        digest = sha256(Path(first["output_path"]))
        second, _ = a.run_job(base, "remux", {}, stem="same-name")
        assert first["output_path"] != second["output_path"]
        assert sha256(Path(first["output_path"])) == digest
        return {"names": [Path(r["output_path"]).name for r in (first, second)]}
    a.case("queue.output_collision_preserves_previous_result", collisions)
    def unchanged():
        assert sha256(base) == original_hash, "Source changed"
        return {"unchanged": True}
    a.case("safety.synthetic_source_unchanged", unchanged)
