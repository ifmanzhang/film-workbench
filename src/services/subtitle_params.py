"""Helpers for deriving subtitle preset params per media file."""
from __future__ import annotations

import copy
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from src.services.subtitle_finder import find_subtitles_in_folder
from src.services.subtitle_matching import SubtitleIndex, source_key, validate_overrides


SubtitleFinder = Callable[[str, str], Sequence[Mapping[str, Any]]]


def resolve_subtitle_folder_tracks(
    params: dict,
    input_path: str,
    *,
    finder: SubtitleFinder = find_subtitles_in_folder,
    index: SubtitleIndex | None = None,
) -> dict:
    """Inject per-file subtitle matches from ``subtitle_folder`` into ``tracks``."""
    if params.get("_subtitles_resolved"):
        return params
    validate_overrides(params)
    key = source_key(input_path)
    for source, tracks in params.get("subtitle_overrides", {}).items():
        if source_key(source) == key:
            resolved = copy.deepcopy(params)
            resolved["tracks"] = copy.deepcopy(tracks)
            resolved["_subtitles_resolved"] = True
            return resolved
    folder = (params.get("subtitle_folder") or "").strip()
    if not folder:
        return params

    matched = ((index or SubtitleIndex.from_folder(folder)).automatic(input_path)
               if finder is find_subtitles_in_folder else finder(input_path, folder))

    default_lang = (params.get("subtitle_default_lang") or "").strip() or "und"
    tracks = [
        {
            "path": match["path"],
            **match,
            "language": match.get("language") if match.get("language") not in (None, "", "und") else default_lang,
            "track_name": match.get("track_name", Path(match["path"]).stem),
        }
        for match in matched
    ]
    resolved = copy.deepcopy(params)
    resolved["tracks"] = tracks
    resolved["_subtitles_resolved"] = True
    return resolved
