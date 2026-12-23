"""Helpers for deriving safe output file and directory names."""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Mapping

from src.services.episode_matcher import (
    extract_series_from_title,
    localize_folder_name,
    parse_episode_info,
)


_FILENAME_FORBIDDEN_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')
_WINDOWS_RESERVED_NAMES = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}

_OPERATION_TAGS = {
    "remux": "Remux",
    "transcode": "转码",
    "subtitle": "字幕",
    "downsample": "降采样",
    "denoise": "降噪",
    "remux_bluray": "蓝光Remux",
    "set_default_tracks": "默认轨道",
}

_MKV_OUTPUT_OPERATIONS = {
    "transcode",
    "downsample",
    "denoise",
    "subtitle",
    "remux",
    "remux_bluray",
}


def sanitize_path_component(name: str) -> str:
    """Normalize arbitrary text into one Windows-safe path component."""
    cleaned = _FILENAME_FORBIDDEN_RE.sub(" ", name).strip()
    cleaned = re.sub(r"\s+", " ", cleaned)
    cleaned = cleaned.rstrip(". ")
    if cleaned.partition(".")[0].upper() in _WINDOWS_RESERVED_NAMES:
        cleaned = f"_{cleaned}"
    return cleaned


def sanitize_stem(name: str) -> str:
    """Normalize arbitrary text into a Windows-safe filename stem."""
    return sanitize_path_component(name)


def resolve_output_stem(params: Mapping[str, Any], media_title: str | None) -> str:
    """Return the preferred output stem without an extension.

    Title wins over preset ``output_stem`` so matched or manually edited media names
    are reflected in actual output files.
    """
    disc = _disc_source(params)
    if disc is not None:
        return sanitize_stem(str(params.get("output_stem") or (disc.stem if params.get("iso_path") else disc.name)))
    title = (media_title or "").strip()
    if title:
        sanitized = sanitize_stem(title)
        if sanitized:
            return sanitized

    explicit = params.get("output_stem") or ""
    if not isinstance(explicit, str):
        explicit = str(explicit)
    return sanitize_stem(explicit)


def _disc_source(params: Mapping[str, Any]) -> Path | None:
    value = params.get("iso_path") or params.get("bdmv_dir")
    if not value:
        return None
    path = Path(str(value))
    return path.parent if not params.get("iso_path") and path.name.upper() == "BDMV" else path


def resolve_output_dir(
    operation: str,
    params: Mapping[str, Any],
    media_path: str,
    media_title: str | None = None,
    *,
    global_output_dir: str | None = None,
) -> str:
    """Derive the destination directory without touching the filesystem.

    An explicit preset directory wins over the global setting. With neither set,
    output stays beside the source folder for backwards compatibility.
    """
    disc = _disc_source(params) if operation == "remux_bluray" else None
    src_parent = disc if disc is not None else Path(media_path).parent

    tags: list[str] = []
    operation_tag = _OPERATION_TAGS.get(operation)
    if operation_tag:
        tags.append(operation_tag)

    feature_tags = params.get("feature_tags") or ()
    if isinstance(feature_tags, str):
        feature_tags = (feature_tags,)
    for raw_tag in feature_tags:
        tag = str(raw_tag).strip()
        if tag and tag not in tags:
            tags.append(tag)

    subdir_name = disc.stem if disc is not None and params.get("iso_path") else src_parent.name
    title = "" if disc is not None else (media_title or "").strip()
    if title:
        localized_series = extract_series_from_title(title)
        episode = parse_episode_info(media_path)
        if localized_series and episode and episode["series"]:
            subdir_name = localize_folder_name(
                subdir_name,
                episode["series"],
                localized_series,
            )

    subdir_name += "".join(f"【{tag}】" for tag in tags)
    subdir_name = sanitize_path_component(subdir_name) or "processed"

    explicit = params.get("output_dir") or ""
    if not isinstance(explicit, str):
        explicit = str(explicit)
    global_root = global_output_dir or ""
    if not isinstance(global_root, str):
        global_root = str(global_root)

    root = Path(explicit.strip() or global_root.strip() or src_parent.parent)
    return str(root / subdir_name)


def resolve_output_preview(
    operation: str,
    params: Mapping[str, Any],
    media_path: str,
    media_title: str | None = None,
    *,
    global_output_dir: str | None = None,
) -> tuple[str, str]:
    """Return the folder and filename displayed by the output preview bar."""
    if operation == "set_default_tracks":
        return ("原地修改源文件", "不创建输出文件")

    folder_path = resolve_output_dir(
        operation,
        params,
        media_path,
        media_title,
        global_output_dir=global_output_dir,
    )
    stem = resolve_output_stem(params, media_title) or Path(media_path).stem
    suffix = Path(media_path).suffix or ".mkv"
    if operation in _MKV_OUTPUT_OPERATIONS:
        suffix = ".mkv"
    return (Path(folder_path).name, stem + suffix)
