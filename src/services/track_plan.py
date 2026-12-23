"""Resolve source-relative track edits into an ordered, verifiable mux plan."""
from __future__ import annotations

import copy
from collections import Counter
from pathlib import Path

from src.services.language_codes import lang_matches

KINDS = {"video": "v", "audio": "a", "subtitle": "s", "attachment": "t"}


def source_has_track_flags(source: dict) -> bool:
    # TS, AVI and raw audio do not carry Matroska-style default-track flags.
    formats = set(source.get("format", {}).get("format_name", "").split(","))
    return bool(formats & {"matroska", "webm", "mov", "mp4"})


def resolve_tracks(source: dict, params: dict) -> list[dict]:
    rules = {r["stream_index"]: r for r in params.get("track_rules", [])}
    streams = source.get("streams", [])
    if set(rules) - {s["index"] for s in streams}:
        raise ValueError("Selected track no longer exists in this source")
    positions = Counter()
    tracks = []
    for stream in streams:
        kind = stream.get("codec_type")
        if kind not in KINDS:
            continue
        ordinal = positions[kind]
        positions[kind] += 1
        rule = rules.get(stream["index"], {})
        for field in ("codec_type", "codec_name"):
            if field in rule and rule[field] != stream.get(field):
                raise ValueError("Track layout differs from the saved selection; review this file")
        if rule.get("source_language") is not None and not lang_matches(rule["source_language"], stream.get("tags", {}).get("language", "und")):
            raise ValueError("Track languages differ from the saved selection; review this file")
        if not rule.get("keep", True) or (kind == "subtitle" and not params.get("keep_subtitles", True)) or (kind == "attachment" and not params.get("keep_attachments", True)):
            continue
        track = copy.deepcopy(stream)
        track["map"] = f"0:{KINDS[kind]}:{ordinal}"
        track["order"] = rule.get("order", stream["index"])
        track["edited"] = bool(rule)
        tags = track.setdefault("tags", {})
        if "language" in rule:
            tags["language"] = rule["language"]
        if "track_name" in rule:
            tags["title"] = rule["track_name"]
        for key in ("default", "forced"):
            if "is_" + key in rule:
                track.setdefault("disposition", {})[key] = int(rule["is_" + key])
        tracks.append(track)
    tracks.sort(key=lambda t: (t["order"], t["index"]))
    if params.get("mode", "soft") == "soft":
        codecs = {".srt": "subrip", ".ass": "ass", ".ssa": "ass", ".vtt": "webvtt", ".sup": "hdmv_pgs_subtitle"}
        for index, sub in enumerate(params.get("tracks", []), 1):
            tracks.append({"codec_type": "subtitle", "codec_name": codecs.get(Path(sub["path"]).suffix.lower()),
                           "map": f"{index}:s:0", "edited": True, "external": True,
                           "tags": {"language": sub.get("language", "und"), "title": sub.get("track_name", "")},
                           "disposition": {"default": int(sub.get("is_default", False)), "forced": int(sub.get("is_forced", False))}})
    for kind, key in (("audio", "default_audio_lang"), ("subtitle", "default_subtitle_lang")):
        language = params.get(key)
        if not language:
            continue
        candidates = [t for t in tracks if t["codec_type"] == kind]
        selected = next((t for t in candidates if lang_matches(language, t.get("tags", {}).get("language", "und"))), None)
        if language != "none" and selected is None:
            raise ValueError(f"Default {kind} language is missing: {language}")
        for track in candidates:
            track.setdefault("disposition", {})["default"] = int(track is selected)
            track["edited"] = True
    if not tracks:
        raise ValueError("No tracks retained")
    if any(s.get("codec_type") == "video" and not s.get("disposition", {}).get("attached_pic") for s in streams) and not any(
        t["codec_type"] == "video" and not t.get("disposition", {}).get("attached_pic") for t in tracks
    ):
        raise ValueError("Video tracks must be retained")
    for kind in ("audio", "subtitle"):
        candidates = [t for t in tracks if t["codec_type"] == kind]
        if any(t["edited"] for t in candidates) and sum(t.get("disposition", {}).get("default", 0) for t in candidates) > 1:
            raise ValueError(f"Choose at most one default {kind} track")
    # Matroska attachments are header data, not packet tracks. Keep them last
    # so adding subtitles cannot shift packet stream indices across attachments.
    return [t for t in tracks if t["codec_type"] != "attachment"] + [t for t in tracks if t["codec_type"] == "attachment"]


def mux_command(ffmpeg: str, input_path: str, output_path: str, source: dict, params: dict, *, subtitle_start: float = 0,
                replacements: dict[str, str] | None = None) -> list[str]:
    cmd = [ffmpeg, "-y", "-i", input_path]
    if params.get("mode", "soft") == "soft":
        for sub in params.get("tracks", []):
            if subtitle_start > 0:
                cmd += ["-itsoffset", str(-subtitle_start)]
            cmd += ["-i", sub["path"]]
    mapping = {}
    count = len(params.get("tracks", [])) if params.get("mode", "soft") == "soft" else 0
    for index, (original, path) in enumerate((replacements or {}).items(), count + 1):
        cmd += ["-i", path]
        mapping[original] = f"{index}:s:0"
    tracks = resolve_tracks(source, params)
    for track in tracks:
        cmd += ["-map", mapping.get(track["map"], track["map"])]
    cmd += ["-map_metadata", "0", "-map_chapters", "0" if params.get("keep_chapters", True) else "-1", "-c", "copy"]
    if params.get("audio_mode") == "aac_stereo":
        cmd += ["-c:a", "aac", "-ac:a", "2", "-b:a", "192k"]
    for index, track in enumerate(tracks):
        tags = track.get("tags", {})
        for key in ("language", "title"):
            if key in tags:
                cmd += [f"-metadata:s:{index}", f"{key}={tags[key]}"]
        if track.get("disposition") is not None:
            flags = "+".join(k for k, v in track["disposition"].items() if v)
            cmd += [f"-disposition:{index}", flags or "0"]
    duration = float(source.get("format", {}).get("duration") or 0)
    if duration > 0:
        cmd += ["-t", str(duration)]
    return cmd + ["-progress", "pipe:1", output_path]
