from __future__ import annotations
import json
from pathlib import Path
from typing import Any

try:
    from pymediainfo import MediaInfo
    _MEDIAINFO_AVAILABLE = True
except ImportError:
    _MEDIAINFO_AVAILABLE = False


def _safe_int(value: Any) -> int | None:
    try:
        return int(value) if value not in (None, "", "N/A") else None
    except (ValueError, TypeError):
        return None


def _safe_float(value: Any) -> float | None:
    try:
        return float(value) if value not in (None, "", "N/A") else None
    except (ValueError, TypeError):
        return None


def _hdr_format(track) -> str | None:
    hdr = getattr(track, "hdr_format", None) or getattr(track, "hdr_format_commercial", None)
    if hdr:
        return str(hdr)
    transfer = str(getattr(track, "transfer_characteristics", None) or "").lower()
    if "hlg" in transfer or "b67" in transfer or "b-67" in transfer:
        return "HLG"
    if "pq" in transfer or "2084" in transfer:
        return "HDR10"
    return None


def probe(path: str | Path) -> dict[str, Any]:
    """Return a dict with keys: duration_sec, container, streams (list of dicts)."""
    if not _MEDIAINFO_AVAILABLE:
        raise RuntimeError("pymediainfo not installed")

    mi = MediaInfo.parse(str(path))

    result: dict[str, Any] = {
        "duration_sec": None,
        "container": None,
        "streams": [],
    }

    for track in mi.tracks:
        if track.track_type == "General":
            result["container"] = _container_name(
                getattr(track, "format", None) or getattr(track, "file_extension", None)
            )
            dur = getattr(track, "duration", None)
            if dur:
                result["duration_sec"] = float(dur) / 1000.0
            continue

        stream: dict[str, Any] = {
            "stream_index": _safe_int(getattr(track, "streamorder", None)),
            "stream_type": _map_type(track.track_type),
            "codec": getattr(track, "codec_id", None) or getattr(track, "format", None),
            "language": getattr(track, "language", None),
            "title": getattr(track, "title", None),
            "duration_sec": None,
            "width": None,
            "height": None,
            "channels": None,
            "sample_rate": None,
            "bit_depth": None,
            "hdr_format": None,
            "is_default": 1 if getattr(track, "default", "No") == "Yes" else 0,
            "is_forced": 1 if getattr(track, "forced", "No") == "Yes" else 0,
            "raw_json": {},
        }

        dur = getattr(track, "duration", None)
        if dur:
            stream["duration_sec"] = float(dur) / 1000.0

        if track.track_type == "Video":
            stream["width"] = _safe_int(getattr(track, "width", None))
            stream["height"] = _safe_int(getattr(track, "height", None))
            stream["bit_depth"] = _safe_int(getattr(track, "bit_depth", None))
            stream["hdr_format"] = _hdr_format(track)

        elif track.track_type == "Audio":
            stream["channels"] = _safe_int(getattr(track, "channel_s", None))
            stream["sample_rate"] = _safe_int(getattr(track, "sampling_rate", None))
            stream["bit_depth"] = _safe_int(getattr(track, "bit_depth", None))

        stream["raw_json"] = json.dumps(track.to_data(), ensure_ascii=False)
        result["streams"].append(stream)

    return result


def _map_type(mediainfo_type: str) -> str:
    mapping = {
        "Video": "video",
        "Audio": "audio",
        "Text": "subtitle",
        "Image": "attachment",
        "Menu": "attachment",
        "Other": "attachment",
    }
    return mapping.get(mediainfo_type, "attachment")


def _container_name(fmt: str | None) -> str | None:
    if not fmt:
        return None
    fmt = str(fmt).lower()
    if "matroska" in fmt:
        return "mkv"
    if "mp4" in fmt or "mpeg-4" in fmt:
        return "mp4"
    if "avi" in fmt:
        return "avi"
    if "transport stream" in fmt or "m2ts" in fmt or "bdav" in fmt:
        return "m2ts"
    return fmt
