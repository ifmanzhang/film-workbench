"""Expected-media checks performed before a queue publishes its output."""
from __future__ import annotations

from collections import Counter

from src.services.language_codes import lang_matches
from src.services.processing_plan import CODECS, bit_depth, colour_kind, target_dimensions, video_stream
from src.services.track_plan import resolve_tracks, source_has_track_flags


def verify_output(plan, source: dict, output: dict, *, start: float = -1, duration: float = 30) -> dict:
    p = plan.parameters()
    errors = []
    source_duration = float(source.get("format", {}).get("duration") or 0)
    actual_duration = float(output.get("format", {}).get("duration") or 0)
    expected_duration = source_duration if start < 0 else min(duration, max(0, source_duration - start))
    tolerance = max(0.5, expected_duration * 0.01)
    if not plan.reencode and start >= 0:
        tolerance = max(tolerance, 2.0)  # Stream-copy clips are keyframe constrained.
    if expected_duration > 0 and abs(actual_duration - expected_duration) > tolerance:
        errors.append(f"Duration differs: expected {expected_duration:.3f}s, got {actual_duration:.3f}s")
    expected_tracks = resolve_tracks(source, p)
    counts = Counter(s.get("codec_type") for s in expected_tracks)
    actual_counts = Counter(s.get("codec_type") for s in output.get("streams", []))
    for kind in ("video", "audio", "subtitle", "attachment"):
        if actual_counts[kind] != counts[kind]:
            errors.append(f"{kind} track count differs: expected {counts[kind]}, got {actual_counts[kind]}")
    before, after = video_stream(source), video_stream(output)
    if before and after:
        dimensions = (before.get("width", 0), before.get("height", 0))
        if "resize" in plan.stages:
            dimensions = target_dimensions(p.get("resolution", "1920:1080"), dimensions, p.get("only_downscale", False))
        if (after.get("width"), after.get("height")) != dimensions:
            errors.append(f"Video dimensions differ: expected {dimensions}")
        codec = CODECS[p.get("codec", "hevc_nvenc")] if plan.reencode else before.get("codec_name")
        if after.get("codec_name") != codec:
            errors.append(f"Video codec differs: expected {codec}")
        converting = p.get("hdr_mode", "preserve") == "sdr" and colour_kind(source) != "sdr"
        if not converting and bit_depth(after) < bit_depth(before):
            errors.append("Video bit depth was reduced without an explicit conversion")
        if converting:
            if after.get("color_transfer") != "bt709" or after.get("color_primaries") != "bt709" or colour_kind(output) != "sdr":
                errors.append("SDR conversion does not have verified BT.709 signalling")
        elif colour_kind(source) != "sdr":
            for field in ("color_transfer", "color_primaries", "color_space"):
                value = before.get(field)
                if value not in (None, "unknown", "unspecified") and after.get(field) != value:
                    errors.append(f"HDR signal changed: {field}")
            if colour_kind(output) != colour_kind(source):
                errors.append("HDR/Dolby Vision signalling was lost or changed")
            from src.services.hdr_metadata import static_metadata, same_static_metadata
            actual_static = static_metadata(after)
            for name, expected in static_metadata(before).items():
                if not same_static_metadata(name, expected, actual_static.get(name)):
                    errors.append(f"HDR static metadata changed: {name}")
    preserves_flags = source_has_track_flags(source)
    for kind in ("audio", "subtitle"):
        before_tracks = [s for s in expected_tracks if s.get("codec_type") == kind]
        after_tracks = [s for s in output.get("streams", []) if s.get("codec_type") == kind]
        for original, actual in zip(before_tracks, after_tracks):
            if kind == "audio" and p.get("audio_mode") == "aac_stereo":
                if actual.get("codec_name") != "aac" or actual.get("channels") != 2:
                    errors.append("Compatible audio must be AAC stereo")
            elif original.get("codec_name") and original.get("codec_name") != actual.get("codec_name"):
                errors.append(f"Copied {kind} codec changed")
            if kind == "audio" and p.get("audio_mode", "copy") == "copy":
                for field in ("channels", "sample_rate"):
                    expected = original.get(field)
                    if expected not in (None, "", 0, "0") and str(actual.get(field)) != str(expected):
                        errors.append(f"Copied audio {field} changed")
            expected_tags, tags = original.get("tags", {}), actual.get("tags", {})
            if (original.get("edited") or "language" in expected_tags) and not lang_matches(
                expected_tags.get("language") or "und", tags.get("language") or "und"
            ):
                errors.append(f"{kind} language differs from the track plan")
            if (original.get("edited") or "title" in expected_tags) and expected_tags.get("title", "") != tags.get("title", ""):
                errors.append(f"{kind} title differs from the track plan")
            if original.get("edited") or preserves_flags:
                for flag in ("default", "forced"):
                    if original.get("disposition", {}).get(flag, 0) != actual.get("disposition", {}).get(flag, 0):
                        errors.append(f"{kind} {flag} flag differs from the track plan")
    if start < 0 and p.get("keep_chapters", True) and len(output.get("chapters", [])) != len(source.get("chapters", [])):
        errors.append("Chapter count changed")
    if not p.get("keep_chapters", True) and output.get("chapters"):
        errors.append("Chapters were not removed")
    if errors:
        raise ValueError("Output validation failed:\n" + "\n".join(dict.fromkeys(errors)))
    return {"status": "passed", "duration": actual_duration, "tracks": dict(actual_counts),
            "colour": colour_kind(output), "bit_depth": bit_depth(after) if after else None,
            "dimensions": [after.get("width"), after.get("height")] if after else None}
