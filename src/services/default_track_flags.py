"""Resolve default-track language presets into stream flag updates."""
from __future__ import annotations

import copy
from collections.abc import Iterable
from typing import Any

from src.services.language_codes import lang_matches


def _field(row: Any, name: str) -> Any:
    try:
        return row[name]
    except (KeyError, TypeError):
        return getattr(row, name)


def _stream_index(row: Any) -> int:
    return int(_field(row, "stream_index"))


def _matching_flags(streams: list[Any], target_lang: str) -> list[tuple[int, int]]:
    chosen = -1
    for stream in streams:
        if lang_matches(_field(stream, "language"), target_lang):
            chosen = _stream_index(stream)
            break
    if chosen < 0:
        return []
    flags: list[tuple[int, int]] = []
    for stream in streams:
        idx = _stream_index(stream)
        flags.append((idx, 1 if idx == chosen else 0))
    return flags


def resolve_default_track_flags(params: dict, stream_rows: Iterable[Any]) -> dict:
    """Add resolved audio/subtitle flag arrays to a copy of ``params``."""
    audio_lang = (params.get("default_audio_lang") or "").strip().lower()
    subtitle_lang = (params.get("default_subtitle_lang") or "").strip().lower()

    streams = list(stream_rows)
    audio_streams = [
        row for row in streams if (_field(row, "stream_type") or "").lower() == "audio"
    ]
    subtitle_streams = [
        row for row in streams if (_field(row, "stream_type") or "").lower() == "subtitle"
    ]

    audio_flags = _matching_flags(audio_streams, audio_lang) if audio_lang else []
    if subtitle_lang == "none":
        subtitle_flags = [(_stream_index(row), 0) for row in subtitle_streams]
    elif subtitle_lang:
        subtitle_flags = _matching_flags(subtitle_streams, subtitle_lang)
    else:
        subtitle_flags = []

    resolved = copy.deepcopy(params)
    resolved["_resolved_audio_flags"] = audio_flags
    resolved["_resolved_sub_flags"] = subtitle_flags
    return resolved
