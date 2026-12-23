"""Attach shared source rules and output verification to registered processors."""
from __future__ import annotations

from pathlib import Path
import tempfile

from src.services.media_probe import ffprobe_for, probe_media
from src.services.output_contract import verify_output
from src.services.processing_plan import bit_depth, colour_kind, video_stream
from src.services.subprocess_runner import CommandCancelled
from src.processors.base import ProcessorCancelled


def prepare(owner) -> None:
    plan = getattr(owner, "processing_plan", None)
    if plan is None or getattr(owner, "_source_info", None) is not None:
        return
    from src.services.file_fingerprint import ensure_auxiliary_sources_unchanged
    ensure_auxiliary_sources_unchanged(plan.parameters())
    if plan.output_mode != "file":
        return
    ffprobe = ffprobe_for(owner.find_tool("ffmpeg_path", "ffmpeg"))
    try:
        if plan.operation == "remux_bluray":
            from src.services.bluray_inventory import inspect_playlist
            source, _, _ = inspect_playlist(plan.parameters(), ffprobe, owner.find_tool("mkvmerge_path", "mkvmerge"),
                                             cancel_cb=lambda: owner._cancelled)
        else:
            source = probe_media(owner.input_path, ffprobe, cancel_cb=lambda: owner._cancelled)
    except CommandCancelled as exc:
        raise ProcessorCancelled(str(exc)) from exc
    errors = plan.source_errors(source)
    if errors:
        raise ValueError("\n".join(errors))
    from src.services.embedded_subtitles import adjustments_for
    adjustments_for(plan.parameters(), owner.input_path, source)
    owner._source_info = source


def clip_subtitle_replacements(owner, source: str, info: dict, directory: Path, duration: float, *, skip_indices=()) -> dict:
    from src.services.subtitle_timing import crop_subtitle
    extensions = {"subrip": ".srt", "ass": ".ass", "webvtt": ".vtt"}
    replacements = {}
    original = getattr(owner, "_source_info", None)
    start = getattr(owner, "_clip_start", owner.preview_start)
    if original and start >= 0:
        source, info = owner.input_path, original
    else:
        start = 0
    for index, sub in enumerate(s for s in info["streams"] if s.get("codec_type") == "subtitle"):
        if sub.get("index") in skip_indices:
            continue
        suffix = extensions.get(sub.get("codec_name"))
        if not suffix:
            continue
        extracted = directory / f"embedded-{index}{suffix}"
        owner._run_command([owner.find_tool("ffmpeg_path", "ffmpeg"), "-y", "-copyts", "-ss", str(start), "-i", source,
                            "-map", f"0:s:{index}", "-t", str(start + duration), "-c:s", "copy", str(extracted)])
        if extracted.stat().st_size:
            cropped = crop_subtitle(str(extracted), directory / f"cropped-{index}{suffix}", start, duration)
            if cropped:
                replacements[f"0:s:{index}"] = cropped
    return replacements


def finalize_clip(owner) -> None:
    if owner.preview_start < 0 or not getattr(owner, "processing_plan", None) or getattr(owner, "_in_composition", False):
        return
    from src.services.track_plan import mux_command
    output = Path(owner.output_path)
    if output.resolve() == Path(owner.input_path).resolve():
        raise ValueError("A clip must not overwrite its source")
    ffmpeg = owner.find_tool("ffmpeg_path", "ffmpeg")
    info = probe_media(str(output), ffprobe_for(ffmpeg), cancel_cb=lambda: owner._cancelled, cached=False)
    with tempfile.TemporaryDirectory(prefix="film_clip_", dir=output.parent) as directory:
        root = Path(directory)
        duration = min(getattr(owner, "_clip_duration", owner.preview_duration), float(info["format"]["duration"]))
        replacements = clip_subtitle_replacements(owner, str(output), info, root, duration)
        if replacements:
            info["format"]["duration"] = str(duration)
            final = root / "clipped.mkv"
            owner._run_command(mux_command(ffmpeg, str(output), str(final), info, {}, replacements=replacements))
            owner._raise_if_cancelled()
            final.replace(output)


def colour_command(owner, cmd: list[str]) -> list[str]:
    plan = getattr(owner, "processing_plan", None)
    source = getattr(owner, "_source_info", None)
    if not plan or not source or not plan.reencode:
        return cmd
    from src.services.processing_plan import video_stream

    video = video_stream(source)
    p = plan.parameters()
    if plan.picture_operation == "denoise" and "resolution" in p:
        from src.services.processing_plan import target_dimensions
        w, h = target_dimensions(p["resolution"], (video["width"], video["height"]), p.get("only_downscale", False))
        scale = f"scale={w}:{h}:flags=lanczos"
        cmd = list(cmd)
        if "-filter_complex" in cmd:
            index = cmd.index("-filter_complex") + 1
            cmd[index] = cmd[index].replace("[_vout]", f"[_scaled];[_scaled]{scale}[_vout]")
        elif "-vf" in cmd:
            index = cmd.index("-vf") + 1
            cmd[index] += "," + scale
        else:
            cmd[-1:-1] = ["-vf", scale]
    args = []
    if p.get("hdr_mode", "preserve") == "sdr" and colour_kind(source) != "sdr":
        from src.services.colour_pipeline import apply_sdr_filter
        cmd = apply_sdr_filter(cmd)
        args = ["-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709", "-color_range", "tv"]
    else:
        for source_key, option in (("color_primaries", "-color_primaries"), ("color_transfer", "-color_trc"),
                                   ("color_space", "-colorspace"), ("color_range", "-color_range")):
            value = video.get(source_key)
            if value not in (None, "unknown", "unspecified"):
                args += [option, value]
        if bit_depth(video) > 8 and "-hwaccel_output_format" not in cmd:
            args += ["-pix_fmt", "p010le" if "nvenc" in p.get("codec", "hevc_nvenc") else "yuv420p10le"]
        if p.get("codec") == "libx265":
            from src.services.hdr_metadata import x265_metadata
            metadata = x265_metadata(video)
            if metadata:
                args += ["-x265-params", metadata]
    return cmd[:-1] + args + cmd[-1:]


def track_flags_command(owner, cmd: list[str]) -> list[str]:
    from src.services.track_plan import source_has_track_flags
    source = getattr(owner, "_source_info", None)
    if "-i" not in cmd or not source or not source_has_track_flags(source):
        return cmd
    args = []
    # Picture stages keep type-relative track order; explicit edits happen in the final mux.
    # Writing zero is essential: FFmpeg otherwise invents a default for the first track.
    for kind, specifier in (("audio", "a"), ("subtitle", "s")):
        if f"-{specifier}n" in cmd or f"-0:{specifier}?" in cmd:
            continue
        tracks = (s for s in source.get("streams", []) if s.get("codec_type") == kind)
        for index, track in enumerate(tracks):
            flags = "+".join(k for k, value in track.get("disposition", {}).items() if value)
            args += [f"-disposition:{specifier}:{index}", flags or "0"]
    return cmd[:-1] + args + cmd[-1:]


def validate(owner, output: Path) -> dict | None:
    source = getattr(owner, "_source_info", None)
    if not source:
        return None
    try:
        ffprobe = ffprobe_for(owner.find_tool("ffmpeg_path", "ffmpeg"))
        actual = probe_media(str(output), ffprobe,
                             cached=False, cancel_cb=lambda: owner._cancelled)
        if any(s.get("codec_type") == "video" and not s.get("disposition", {}).get("attached_pic") for s in actual["streams"]):
            from src.services.clip_window import verify_first_frame
            verify_first_frame(output, ffprobe, stream_index=video_stream(actual).get("index"), cancel_cb=lambda: owner._cancelled)
    except CommandCancelled as exc:
        raise ProcessorCancelled(str(exc)) from exc
    report = verify_output(getattr(owner, "_validation_plan", owner.processing_plan), source, actual,
                           start=getattr(owner, "_clip_start", owner.preview_start),
                           duration=getattr(owner, "_clip_duration", owner.preview_duration))
    if owner.preview_start >= 0:
        report["clip_start"] = getattr(owner, "_clip_start", owner.preview_start)
    owner.validation_report = report
    return report
