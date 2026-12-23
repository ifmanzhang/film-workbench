"""Short-media checks for per-track anchors and embedded MKV calibration."""
from pathlib import Path

import pysubs2

from .support import sha256


def run(a):
    from src.processors import BuildContext, build_processor
    from src.services.file_fingerprint import fingerprint
    from src.services.preflight import inspect_file
    root = a.root / "subtitle-calibration"
    root.mkdir()
    source = a.fixtures["base"]
    source_info = a.probe(source)
    subtitles = [s for s in source_info["streams"] if s["codec_type"] == "subtitle"]
    original_hash = sha256(source)

    def anchors(*pairs):
        return {"anchors": [{"source_ms": s, "target_ms": t} for s, t in pairs]}

    def cues(path, ordinal, kind="srt"):
        # Compare playback-relative times; AAC priming can shift the container origin.
        result = a.command([a.ffmpeg, "-v", "error", "-i", path, "-map", f"0:s:{ordinal}", "-f", kind, "-"])
        return pysubs2.SSAFile.from_string(result.stdout.decode("utf-8-sig"), format_=kind)

    def params_for(ordinal, timing, path=source):
        stream = subtitles[ordinal]
        return {"mode": "soft", "embedded_subtitle_timing": {str(path): [{
            "stream_index": stream["index"], "codec_name": stream["codec_name"], "timing": timing,
            "source_fingerprint": fingerprint(str(path))}]}}

    def job(params):
        processor = build_processor("subtitle", BuildContext(str(source), params, 3))
        if "preview_start" in params:
            processor.preview_start = params["preview_start"]
            processor.preview_duration = params["preview_duration"]
            processor.preview_seek_mode = "accurate"
        return a.run_job(source, "subtitle", params, processor=processor)

    def embedded(ordinal, clip=False):
        original = cues(source, ordinal, "ass" if ordinal else "srt")
        first = original[0]
        timing = anchors((first.start, 500), (first.end, 2500))
        params = params_for(ordinal, timing)
        if clip:
            params.update(codec="libx265", preview_start=1, preview_duration=1.5)
        item = inspect_file({"id": 1, "path": str(source)}, "subtitle", params, a.ffprobe, output_root=str(root / "preflight"))
        assert not item.errors, item.errors
        assert any("内嵌字幕" in text for text in item.changes)
        row, info = job(params)
        actual = cues(row["output_path"], ordinal, "ass" if ordinal else "srt")
        expected = (0, 1500) if clip else (500, 2500)
        assert abs(actual[0].start - expected[0]) <= 30 and abs(actual[0].end - expected[1]) <= 30, str(actual[0])
        assert actual[0].text == first.text
        if ordinal:
            assert actual.styles[first.style].fontname == original.styles[first.style].fontname
        output_subs = [s for s in info["streams"] if s["codec_type"] == "subtitle"]
        for before, after in zip(subtitles, output_subs):
            assert before.get("tags", {}).get("language") == after.get("tags", {}).get("language")
            for flag in ("default", "forced"):
                assert before["disposition"][flag] == after["disposition"][flag]
        assert sum(s["codec_type"] == "attachment" for s in info["streams"]) == 1
        if not clip:
            assert a.frames(Path(row["output_path"])) == a.frames(source)
            assert len(info["chapters"]) == len(source_info["chapters"])
            other = cues(row["output_path"], 1 - ordinal)
            before = cues(source, 1 - ordinal)
            original_events = [(c.start, c.end, c.text) for c in before]
            output_events = [(c.start, c.end, c.text) for c in other]
            assert output_events == original_events, (original_events, output_events)
        return {"cue_times": [actual[0].start, actual[0].end], "metadata_and_style_retained": True}

    for ordinal, kind in enumerate(("srt", "ass")):
        a.case("subtitle_calibration.embedded_" + kind, lambda i=ordinal: embedded(i))
        a.case("subtitle_calibration.embedded_" + kind + "_clip", lambda i=ordinal: embedded(i, True))

    def empty_clip():
        params = params_for(0, anchors((0, 10000)))
        params.update(codec="libx265", preview_start=1, preview_duration=1)
        row, info = job(params)
        actual = [s for s in info["streams"] if s["codec_type"] == "subtitle"]
        assert len(actual) == 1 and actual[0]["codec_name"] == "ass"
        return {"empty_calibrated_track_omitted_without_original_fallback": True}
    a.case("subtitle_calibration.empty_clip", empty_clip)

    external = root / "external.srt"
    external.write_text("1\n00:00:01,000 --> 00:00:02,000\nANCHOR CHECK\n", encoding="utf-8")
    external_hash = sha256(external)
    timing = anchors((1000, 1460), (2000, 2420))
    timed_track = {"path": str(external), "timing": timing, "calibration_fingerprint": fingerprint(str(external))}

    def combined():
        params = params_for(0, anchors((0, 200)))
        params.update(subtitle_timing={"offset_ms": 100}, tracks=[timed_track, {"path": str(external), "timing": {}}])
        row, info = job(params)
        first, second = cues(row["output_path"], 2)[0], cues(row["output_path"], 3)[0]
        assert abs(first.start - 1460) <= 30 and abs(first.end - 2420) <= 30
        assert abs(second.start - 1000) <= 30 and abs(second.end - 2000) <= 30
        assert a.frames(Path(row["output_path"])) == a.frames(source)
        return {"per_track_overrides_global": True, "external_and_embedded_combined": True}
    a.case("subtitle_calibration.combined_per_track", combined)

    reference = root / "reference.srt"
    reference.write_text("1\n00:00:01,460 --> 00:00:02,420\nANCHOR CHECK\n", encoding="utf-8")
    hard = {"mode": "hard", "codec": "libx265", "cq": 32, "tracks": [timed_track]}
    control = {**hard, "tracks": [{"path": str(reference)}]}

    def burn():
        output, _ = job(hard)
        expected, _ = job(control)
        assert a.frames(Path(output["output_path"])) == a.frames(Path(expected["output_path"]))
        return {"anchor_burn_matches_timed_reference": True}
    a.case("subtitle_calibration.burn", burn)

    def preview(mode):
        from PyQt6.QtGui import QImage
        from src.ui.render_params import build_render_params_from_process_params
        from src.workers.frame_worker import FrameWorker
        images = []
        for index, params in enumerate((hard, control)):
            directory = root / f"{mode}-{index}"
            directory.mkdir()
            options = build_render_params_from_process_params(a.conn, "subtitle", params)
            options.pop("tags")
            worker = FrameWorker(a.ffmpeg, str(source), 1.75, str(directory), preview_mode=mode, **options)
            done, errors = [], []
            worker.finished.connect(lambda *values: done.extend(values))
            worker.error.connect(errors.append)
            worker.run()
            assert done and not errors, errors
            images.append(QImage(done[1]))
        assert not images[0].isNull() and images[0] == images[1]
        return {"anchor_preview_matches_reference": True}
    for mode in ("quick", "encoded"):
        a.case("subtitle_calibration.preview_" + mode, lambda m=mode: preview(m))

    def changed_source():
        disposable = a.copy_fixture("base", "changed-calibration.mkv")
        params = params_for(0, timing, disposable)
        with disposable.open("ab") as file:
            file.write(b"changed")
        item = inspect_file({"id": 1, "path": str(disposable)}, "subtitle", params, a.ffprobe)
        assert item.errors and any("变化" in x for x in item.errors), item.errors
        return {"stale_source_rejected": True}
    a.case("subtitle_calibration.changed_source", changed_source)

    def shifted_into_clip(kind):
        sub = root / f"early.{kind}"
        text = pysubs2.SSAFile()
        text.append(pysubs2.SSAEvent(start=0, end=500, text="SHIFT INTO CLIP"))
        text.save(str(sub), encoding="utf-8")
        media = root / f"early-{kind}.mkv"
        a.command([a.ffmpeg, "-v", "error", "-n", "-i", source, "-i", sub,
                   "-map", "0:v:0", "-map", "0:a:0", "-map", "1:s:0", "-c", "copy", media])
        stream = next(s for s in a.probe(media)["streams"] if s["codec_type"] == "subtitle")
        values = {"mode": "soft", "codec": "libx265", "preview_start": 1, "preview_duration": 1.5,
                  "embedded_subtitle_timing": {str(media): [{"stream_index": stream["index"], "codec_name": stream["codec_name"],
                      "timing": anchors((0, 1500)), "source_fingerprint": fingerprint(str(media))}]}}
        processor = build_processor("subtitle", BuildContext(str(media), values, 3))
        processor.preview_start, processor.preview_duration, processor.preview_seek_mode = 1, 1.5, "accurate"
        row, info = a.run_job(media, "subtitle", values, processor=processor)
        actual = cues(row["output_path"], 0)
        assert len(actual) == 1 and actual[0].text == "SHIFT INTO CLIP"
        assert abs(actual[0].start - 500) <= 30 and abs(actual[0].end - 1000) <= 30
        assert next(s for s in info["streams"] if s["codec_type"] == "subtitle")["codec_name"] == stream["codec_name"]
        return {"original_cue_before_clip_retained_after_shift": True, "codec": stream["codec_name"]}
    for kind in ("srt", "vtt"):
        a.case("subtitle_calibration.shift_into_clip_" + kind, lambda k=kind: shifted_into_clip(k))

    def unchanged():
        assert sha256(source) == original_hash and sha256(external) == external_hash
        assert not list(a.root.rglob("film_chain_*")) and not list(a.root.rglob("film_sub_burn_*"))
        return {"original_media_unchanged": True, "processing_copies_removed": True}
    a.case("subtitle_calibration.originals_and_cleanup", unchanged)
