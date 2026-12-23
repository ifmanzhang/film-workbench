"""Short real-tool checks for external subtitle timing, clips and previews."""
from pathlib import Path

import pysubs2

from .support import sha256


def run(a):
    from src.processors import BuildContext, build_processor
    from src.services.subtitle_params import resolve_subtitle_folder_tracks
    from src.services.preflight import inspect_file
    root = a.root / "timing"
    root.mkdir()
    timing = {"offset_ms": 500, "fps_in": "24", "fps_out": "25"}
    paths = {}
    for kind in ("srt", "ass"):
        path = root / ("Film.S01E01." + ("eng." if kind == "srt" else "chi.") + kind)
        subs = pysubs2.SSAFile()
        subs.info.update(PlayResX="384", PlayResY="216")
        subs.styles["Default"].fontname = "Arial"
        subs.styles["Default"].fontsize = 22
        subs.append(pysubs2.SSAEvent(start=1000, end=2000, text="TIMING CHECK"))
        subs.save(str(path), encoding="utf-8")
        paths[kind] = path
    before = {p: sha256(p) for p in paths.values()}

    def cues(path, index):
        result = a.command([a.ffmpeg, "-v", "error", "-i", path, "-map", f"0:s:{index}", "-f", "srt", "-"])
        return pysubs2.SSAFile.from_string(result.stdout.decode("utf-8-sig"), format_="srt")

    def run_job(params):
        processor = build_processor("subtitle", BuildContext(str(a.fixtures["base"]), params, 3))
        if "preview_start" in params:
            processor.preview_start = params["preview_start"]
            processor.preview_duration = params["preview_duration"]
            processor.preview_seek_mode = "accurate"
        row, info = a.run_job(a.fixtures["base"], "subtitle", params, processor=processor)
        if "preview_start" in params:
            assert abs(float(info["format"]["duration"]) - params["preview_duration"]) < .2
        return row, info

    def soft(kind, offset=500, clip=False):
        params = {"mode": "soft", "tracks": [{"path": str(paths[kind])}],
                  "subtitle_timing": {**timing, "offset_ms": offset}}
        expected = (1460, 2420) if offset == 500 else (0, 920)
        if clip:
            params.update(codec="libx265", preview_start=1, preview_duration=1.5)
            expected = (460, 1420)
        row, info = run_job(params)
        count = len([s for s in info["streams"] if s["codec_type"] == "subtitle"])
        actual = cues(row["output_path"], count - 1)
        assert len(actual) == 1
        assert abs(actual[0].start - expected[0]) <= 30 and abs(actual[0].end - expected[1]) <= 30, str(actual[0])
        if not clip:
            assert a.frames(Path(row["output_path"])) == a.frames(a.fixtures["base"])
            original = cues(a.fixtures["base"], 0)
            unchanged = cues(row["output_path"], 0)
            assert [(s.start, s.end, s.text) for s in original] == [(s.start, s.end, s.text) for s in unchanged]
        return {"times_ms": [actual[0].start, actual[0].end], "expected_ms": expected, "clip": clip}
    for kind in paths:
        a.case("subtitle_timing.soft_" + kind, lambda k=kind: soft(k))
    a.case("subtitle_timing.negative_offset", lambda: soft("srt", -1000))
    a.case("subtitle_timing.composed_nonzero_clip", lambda: soft("srt", clip=True))

    def folder():
        params = resolve_subtitle_folder_tracks({"mode": "soft", "subtitle_folder": str(root), "subtitle_timing": timing}, str(a.fixtures["base"]))
        assert len(params["tracks"]) == 2 and params["subtitle_timing"] == timing
        row, info = a.run_job(a.fixtures["base"], "subtitle", params)
        for index in (2, 3):
            events = cues(row["output_path"], index)
            assert abs(events[0].start - 1460) <= 30
        mid = a.import_media(a.fixtures["base"])
        result = inspect_file({"id": mid, "path": str(a.fixtures["base"])}, "subtitle", params, a.ffprobe,
                              output_root=str(a.root / "preflight"))
        assert not result.errors, result.errors
        assert any("+500" in text for text in result.changes)
        return {"matched_tracks": len(params["tracks"]), "preflight_timing_visible": True}
    a.case("subtitle_timing.folder_match_and_preflight", folder)

    control = root / "expected.srt"
    control.write_text("1\n00:00:01,460 --> 00:00:02,420\nTIMING CHECK\n", encoding="utf-8")
    params = {"mode": "hard", "codec": "libx265", "cq": 32, "tracks": [{"path": str(paths["srt"])}], "subtitle_timing": timing}
    reference = {**params, "tracks": [{"path": str(control)}]}
    reference.pop("subtitle_timing")

    def hard(clip=False):
        extra = {"preview_start": 1, "preview_duration": 1.5} if clip else {}
        row, _ = run_job({**params, **extra})
        expected, _ = run_job({**reference, **extra})
        assert a.frames(Path(row["output_path"])) == a.frames(Path(expected["output_path"]))
        return {"matches_explicitly_timed_control": True, "clip": clip}
    a.case("subtitle_timing.hard_export", hard)
    a.case("subtitle_timing.hard_nonzero_clip", lambda: hard(True))

    def preview(mode):
        from PyQt6.QtGui import QImage
        from src.ui.render_params import build_render_params_from_process_params
        from src.workers.frame_worker import FrameWorker
        results = []
        for index, values in enumerate((params, reference)):
            directory = root / f"{mode}-{index}"
            directory.mkdir()
            options = build_render_params_from_process_params(a.conn, "subtitle", values)
            options.pop("tags")
            done, errors = [], []
            worker = FrameWorker(a.ffmpeg, str(a.fixtures["base"]), 1.75, str(directory), preview_mode=mode, **options)
            worker.finished.connect(lambda *paths: done.extend(paths))
            worker.error.connect(errors.append)
            worker.run()
            assert done and not errors, errors
            results.append(QImage(done[1]))
        assert not results[0].isNull() and results[0] == results[1]
        return {"matches_explicitly_timed_control": True}
    for mode in ("quick", "encoded"):
        a.case("subtitle_timing.preview_" + mode, lambda m=mode: preview(m))

    def unchanged():
        assert all(sha256(path) == digest for path, digest in before.items())
        assert not list(a.root.rglob("film_sub_burn_*"))
        return {"source_subtitles_unchanged": True, "temporary_burn_copies_removed": True}
    a.case("subtitle_timing.source_and_cleanup", unchanged)
