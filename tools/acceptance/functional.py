"""Independent short workflow scenarios, with real outputs and controlled faults."""
from __future__ import annotations

import copy
import json
from pathlib import Path

import pysubs2

from .processing import streams, verify_media
from .support import sha256


def run(a):
    from src.core.database import get_streams_for_media, set_setting
    from src.processors import BuildContext, build_processor
    from src.services.default_track_flags import resolve_default_track_flags
    from src.services.language_codes import lang_matches

    originals = {path: sha256(path) for path in a.fixtures.values()}
    base = a.fixtures["base"]

    def lossless_container(name):
        source = a.fixtures[name]
        row, info = a.run_job(source, "remux", {})
        verify_media(a, source, info)
        assert a.frames(Path(row["output_path"])) == a.frames(source)
        return {"container": name, "decoded_picture_unchanged": True}

    for name in ("m4v", "ts"):
        a.case("functional.lossless_container." + name, lambda name=name: lossless_container(name))

    def special_names():
        source = a.copy_fixture("base", "Film's [mix], 100% \u6d4b\u8bd5.mkv")
        row, info = a.run_job(source, "remux", {}, stem="Result's [mix], 100% \u6d4b\u8bd5")
        verify_media(a, source, info)
        output = Path(row["output_path"])
        assert output.name == "Result's [mix], 100% \u6d4b\u8bd5.mkv"
        assert a.frames(output) == a.frames(source)
        return {"unicode_quotes_brackets_percent_preserved": True}

    a.case("functional.special_source_and_output_names", special_names)

    def no_default_tracks(operation):
        source = a.copy_fixture("base", f"no-default-{operation}.mkv")
        a.command([a.tool_status["mkvpropedit"], source,
                   "--edit", "track:a1", "--set", "flag-default=0", "--set", "name=Original mix",
                   "--edit", "track:a2", "--set", "flag-default=0",
                   "--edit", "track:s1", "--set", "flag-default=0",
                   "--edit", "track:s2", "--set", "flag-default=0", "--set", "flag-forced=1"])
        digest = sha256(source)
        params = {} if operation.startswith("remux") else {"codec": "libx265"}
        op = operation
        if operation.startswith("denoise_"):
            op = "denoise"
            params["algo"] = "knlm_cl" if operation == "denoise_vs" else "hqdn3d"
        elif operation == "remux_clip":
            op = "remux"
        processor = build_processor(op, BuildContext(str(source), params, 3))
        if operation.startswith("denoise_"):
            from src.processors.denoise import DenoiseVapourSynth
            assert isinstance(processor, DenoiseVapourSynth) == (operation == "denoise_vs")
        if operation == "remux_clip":
            processor.preview_start, processor.preview_duration = 0, 3
        row, info = a.run_job(source, op, params, processor=processor)
        verify_media(a, source, info, codec="hevc" if op != "remux" else None)
        assert all(not s["disposition"]["default"] for s in [*streams(info, "audio"), *streams(info, "subtitle")])
        assert streams(info, "subtitle")[1]["disposition"]["forced"] == 1
        assert streams(info, "audio")[0]["tags"]["title"] == "Original mix"
        assert sha256(source) == digest and len(a.frames(Path(row["output_path"]))) == len(a.frames(source))
        return {"no_default_tracks_preserved": True, "forced_subtitle_and_title_preserved": True}

    for operation in ("remux", "remux_clip", "transcode", "denoise_ffmpeg", "denoise_vs"):
        a.case("functional.no_default_tracks." + operation, lambda operation=operation: no_default_tracks(operation))

    def special_burn_path():
        sub = a.copy_fixture("srt", "Caption's [en], 100% \u6d4b\u8bd5.srt")
        params = {"codec": "libx265", "cq": 26, "keep_subtitles": False}
        plain, _ = a.run_job(base, "transcode", params)
        burned, info = a.run_job(base, "subtitle", {**params, "mode": "hard", "tracks": [{"path": str(sub)}]})
        assert not streams(info, "subtitle")
        plain_frames, burned_frames = a.frames(Path(plain["output_path"])), a.frames(Path(burned["output_path"]))
        assert len(plain_frames) == len(burned_frames) == len(a.frames(base))
        assert plain_frames != burned_frames, "Burn-in made no visible change"
        return {"special_subtitle_path_burned": True, "original_subtitles_removed": True}

    a.case("functional.hard_subtitle_special_path", special_burn_path)

    def combined_tracks():
        params = {"keep_subtitles": False, "keep_attachments": False, "keep_chapters": False,
                  "audio_mode": "aac_stereo", "default_audio_lang": "zho", "default_subtitle_lang": "chi",
                  "track_rules": [{"stream_index": 2, "order": 0, "track_name": "\u4e2d\u6587\u97f3\u8f68"}],
                  "tracks": [{"path": str(a.fixtures["srt"]), "language": "zho", "track_name": "Timed captions",
                              "is_forced": True, "timing": {"offset_ms": 250, "fps_in": "24", "fps_out": "25"}}]}
        row, info = a.run_job(base, "remux", params)
        output = Path(row["output_path"])
        assert a.frames(output) == a.frames(base)
        audio, subtitles = streams(info, "audio"), streams(info, "subtitle")
        assert len(audio) == 2 and all(s["codec_name"] == "aac" and s["channels"] == 2 for s in audio)
        assert [s["disposition"]["default"] for s in audio] == [1, 0]
        assert lang_matches(audio[0]["tags"]["language"], "chi")
        assert len(subtitles) == 1 and subtitles[0]["disposition"]["default"] == 1
        assert subtitles[0]["disposition"]["forced"] == 1
        assert not streams(info, "attachment") and not info["chapters"]
        text = a.command([a.ffmpeg, "-v", "error", "-i", output, "-map", "0:s:0", "-f", "srt", "-"]).stdout.decode()
        cues = pysubs2.SSAFile.from_string(text, format_="srt")
        # AAC priming can shift every output track; subtitle timing must stay relative to the picture.
        source_start = float(streams(a.probe(base), "video")[0]["start_time"])
        output_start = float(streams(info, "video")[0]["start_time"])
        shift = round((output_start - source_start) * 1000)
        assert len(cues) == 1 and (cues[0].start - shift, cues[0].end - shift) == (250, 2938), (text, shift)
        return {"lossless_picture": True, "audio_reordered_and_converted": True,
                "subtitle_timing_ms": [250, 2938], "container_shift_ms": shift}

    a.case("functional.combined_audio_subtitles_flags_and_exclusions", combined_tracks)

    def portrait(resolution, only_downscale, dimensions):
        path = a.root / "fixtures/portrait.mkv"
        if not path.exists():
            a.command([a.ffmpeg, "-v", "error", "-n", "-f", "lavfi", "-i", "testsrc2=size=192x320:rate=12:duration=3",
                       "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", path])
        row, info = a.run_job(path, "downsample", {"codec": "libx265", "resolution": resolution,
                            "only_downscale": only_downscale, "use_gpu_scale": False})
        verify_media(a, path, info, codec="hevc", dims=dimensions)
        assert len(a.frames(Path(row["output_path"]))) == 36
        return {"dimensions": dimensions, "only_downscale": only_downscale}

    a.case("functional.portrait_auto_resize", lambda: portrait("108:-2", False, (108, 180)))
    a.case("functional.portrait_never_upscales", lambda: portrait("-2:1080", True, (192, 320)))

    def odd_dimensions():
        row, info = a.run_job(base, "downsample", {"codec": "libx265", "resolution": "191:107", "use_gpu_scale": False})
        verify_media(a, base, info, dims=(192, 108))
        assert len(a.frames(Path(row["output_path"]))) == len(a.frames(base))
        return {"rounded_dimensions": [192, 108]}

    a.case("functional.odd_resolution_even_rounding", odd_dimensions)

    def audio_only():
        row, info = a.run_job(a.fixtures["flac"], "remux", {"audio_mode": "aac_stereo"})
        audio = streams(info, "audio")
        assert not streams(info, "video") and len(audio) == 1
        assert audio[0]["codec_name"] == "aac" and audio[0]["channels"] == 2
        a.command([a.ffmpeg, "-v", "error", "-i", row["output_path"], "-f", "null", "-"])
        return {"audio_only_aac_stereo_decoded": True}

    a.case("functional.audio_only_compatibility", audio_only)

    def cancelled_in_place():
        source = a.copy_fixture("base", "cancelled-defaults.mkv")
        digest = sha256(source)
        media_id = a.import_media(source)
        params = resolve_default_track_flags({"default_audio_lang": "chi"}, get_streams_for_media(a.conn, media_id))
        assert params["_resolved_audio_flags"]
        jid, worker = a.make_job(source, "set_default_tracks", params)
        before = [tuple(row) for row in a.conn.execute("SELECT * FROM media_streams WHERE media_id=(SELECT file_id FROM processing_jobs WHERE id=?)", (jid,))]
        worker.cancel()
        worker.run()
        job = a.conn.execute("SELECT * FROM processing_jobs WHERE id=?", (jid,)).fetchone()
        after = [tuple(row) for row in a.conn.execute("SELECT * FROM media_streams WHERE media_id=?", (job["file_id"],))]
        assert job["status"] == "cancelled" and not job["output_path"]
        assert sha256(source) == digest and before == after
        return {"cancelled_before_start": True, "file_and_database_tracks_unchanged": True}

    a.case("functional.cancel_in_place_before_start", cancelled_in_place)

    def immutable_request():
        params = {"codec": "libx265", "cq": 26}
        jid, worker = a.make_job(base, "transcode", params, stem="saved-request")
        params.update(codec="unsupported", cq=-1)
        set_setting(a.conn, "output_dir", str(a.root / "changed-output-root"))
        a.conn.commit()
        try:
            worker.run()
        finally:
            set_setting(a.conn, "output_dir", str(a.root / "outputs"))
            a.conn.commit()
        job = a.conn.execute("SELECT * FROM processing_jobs WHERE id=?", (jid,)).fetchone()
        assert job["status"] == "done", job["error_msg"]
        assert json.loads(job["params"])["codec"] == "libx265"
        assert Path(job["output_path"]) == a.root / "outputs/saved-request.mkv"
        assert not (a.root / "changed-output-root").exists()
        verify_media(a, base, a.probe(Path(job["output_path"])), codec="hevc")
        return {"request_and_output_destination_retained": True}

    a.case("functional.queued_request_is_detached_from_later_edits", immutable_request)

    def cancel_retry():
        first, _ = a.run_job(base, "remux", {}, stem="retry-same-name")
        original_output = Path(first["output_path"])
        digest = sha256(original_output)
        params = {"codec": "libx265"}
        processor = build_processor("transcode", BuildContext(str(base), params, 3))
        jid, worker = a.make_job(base, "transcode", params, processor=processor, stem="retry-same-name")
        original_run = processor.run

        def cancel_before_publish(progress_cb=None, log_cb=None):
            original_run(progress_cb=progress_cb, log_cb=log_cb)
            assert Path(processor.output_path).is_file()
            worker.cancel()

        processor.run = cancel_before_publish
        worker.run()
        cancelled = a.conn.execute("SELECT * FROM processing_jobs WHERE id=?", (jid,)).fetchone()
        assert cancelled["status"] == "cancelled" and not cancelled["output_path"]
        assert not list((a.root / "outputs").glob("*.partial.mkv"))
        retried, info = a.run_job(base, "transcode", {"codec": "libx265"}, stem="retry-same-name")
        assert Path(retried["output_path"]) != original_output and sha256(original_output) == digest
        verify_media(a, base, info, codec="hevc")
        return {"cancelled_before_publish_then_succeeded": True, "existing_output_unchanged": True}

    a.case("functional.cancel_resubmit_preserves_existing_output", cancel_retry)

    def damaged_output():
        processor = build_processor("remux", BuildContext(str(base), {}, 3))
        original_run = processor.run

        def lose_language(progress_cb=None, log_cb=None):
            original_run(progress_cb=progress_cb, log_cb=log_cb)
            a.command([a.tool_status["mkvpropedit"], processor.output_path, "--edit", "track:a1", "--set", "language=und"])

        processor.run = lose_language
        before = set((a.root / "outputs").iterdir())
        row, _ = a.run_job(base, "remux", {}, processor=processor, expected="error")
        assert "language" in row["error_msg"]
        assert set((a.root / "outputs").iterdir()) == before
        return {"invalid_result_not_published": True, "partial_cleaned": True}

    a.case("functional.damaged_output_is_not_published", damaged_output)

    def mixed_preflight():
        from src.services.preflight import inspect_batch
        params = {"keep_subtitles": False}
        original = copy.deepcopy(params)
        root = a.root / "preflight-does-not-create"
        rows = [{"id": a.import_media(base), "path": str(base), "title": "Valid"},
                {"id": -1, "path": str(a.root / "missing.mkv"), "title": "Missing"}]
        items = inspect_batch(rows, "remux", params, a.ffprobe, output_root=str(root))
        assert not items[0].errors and items[1].errors
        assert "_preflight_fingerprint" in items[0].params
        assert params == original and not root.exists()
        return {"mixed_batch_independent_results": True, "inspection_readonly": True}

    a.case("functional.mixed_valid_and_missing_preflight", mixed_preflight)

    def originals_unchanged():
        assert all(sha256(path) == digest for path, digest in originals.items())
        assert not list((a.root / "outputs").glob("*.partial.mkv"))
        assert not list((a.root / "outputs").glob("film_chain_*"))
        return {"original_fixture_count": len(originals), "sources_unchanged": True, "no_partial_or_chain_leaks": True}

    a.case("functional.safety_and_cleanup", originals_unchanged)
