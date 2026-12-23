"""Accurate previews execute the same registered processor as queued exports."""
from __future__ import annotations

import tempfile
from pathlib import Path

from src.processors import BuildContext, build_processor
from src.processors.planned import validate
from src.services.colour_pipeline import SDR_FILTER
from src.services.media_probe import ffprobe_for, probe_media
from src.services.processing_plan import colour_kind, compile_plan
from .ffmpeg_extract import extract_single_frame


def inspect_request(worker):
    request = worker._processing_request
    from src.services.subtitle_params import resolve_subtitle_folder_tracks
    request = {**request, "params": resolve_subtitle_folder_tracks(request["params"], worker._video)}
    worker._processing_request = request
    plan = compile_plan(request["operation"], request["params"])
    if request["params"].get("mode") == "hard":
        tracks = request["params"].get("tracks", [])
        if len(tracks) != 1:
            raise ValueError("硬字幕必须明确选择一个字幕文件")
        worker._filter = "subtitles=filename='" + tracks[0]["path"].replace("\\", "/") + "'"
    info = probe_media(worker._video, ffprobe_for(worker._ffmpeg), cancel_cb=worker.isInterruptionRequested)
    errors = plan.source_errors(info)
    if errors:
        raise ValueError("\n".join(errors))
    kind = colour_kind(info)
    if kind == "dv":
        raise ValueError("Dolby Vision 的 PNG 预览不能作为色彩依据。请导出短片段，在目标播放器中确认。")
    if worker._preview_mode == "quick" and (kind != "sdr" or ("denoise" in plan.stages and "resize" in plan.stages)):
        raise ValueError("HDR 或组合处理请使用「编码预览」。HDR 预览将以 SDR 显示。")
    return plan, info


def render_encoded(worker, orig: str, processed: str, plan, info):
    request = worker._processing_request
    time_sec = worker._time_sec
    duration = float(info.get("format", {}).get("duration") or 0)
    if time_sec < 0 or time_sec >= duration:
        raise ValueError("预览时间超出媒体时长")
    kind = colour_kind(info)
    display_filter = SDR_FILTER if kind != "sdr" else ""
    if not plan.reencode:
        for path in (orig, processed):
            ok, error = extract_single_frame(worker._ffmpeg, worker._video, time_sec, path, display_filter,
                                             worker._tmp_dir, cancel_cb=worker.isInterruptionRequested)
            if not ok:
                raise ValueError(error)
        return
    start = max(0, time_sec - 1)
    with tempfile.TemporaryDirectory(prefix="encoded_", dir=worker._tmp_dir) as directory:
        processor = build_processor(request["operation"], BuildContext(worker._video, request["params"], duration))
        worker._processor = processor
        try:
            if worker.isInterruptionRequested():
                processor.cancel()
            processor.output_path = str(Path(directory) / "preview.mkv")
            processor.preview_start = start
            processor.preview_duration = min(3, duration - start)
            processor.preview_seek_mode = "accurate"
            processor.run()
            validate(processor, Path(processor.output_path))
            output_filter = "" if request["params"].get("hdr_mode") == "sdr" else display_filter
            for source, point, path, vf in ((worker._video, time_sec, orig, display_filter),
                                           (processor.output_path, time_sec - start, processed, output_filter)):
                ok, error = extract_single_frame(worker._ffmpeg, source, point, path, vf, worker._tmp_dir,
                                                 cancel_cb=worker.isInterruptionRequested)
                if not ok:
                    raise ValueError(error)
        finally:
            processor.cleanup()
            worker._processor = None
