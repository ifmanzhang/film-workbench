"""Coverage calculation for default-track preset choices."""
from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from src.services.language_codes import lang_matches


def _field(row: Any, name: str) -> Any:
    try:
        return row[name]
    except (KeyError, TypeError):
        return getattr(row, name)


def count_matching_media(
    media_ids: Iterable[int],
    stream_rows: Iterable[Any],
    *,
    audio_lang: str,
    subtitle_lang: str,
) -> tuple[int, int]:
    """Return ``(matched, total)`` for default-track language coverage.

    Empty audio/subtitle targets mean "do not modify that track type". A
    subtitle target of ``none`` always matches because it clears subtitle
    defaults without needing a language-specific subtitle stream.
    """
    ids = list(media_ids)
    by_media: dict[int, dict[str, list[str]]] = {
        media_id: {"audio": [], "sub": []} for media_id in ids
    }
    for row in stream_rows:
        media_id = int(_field(row, "media_id"))
        if media_id not in by_media:
            continue
        stream_type = (_field(row, "stream_type") or "").lower()
        lang = (_field(row, "language") or "").lower()
        if stream_type == "audio":
            by_media[media_id]["audio"].append(lang)
        elif stream_type == "subtitle":
            by_media[media_id]["sub"].append(lang)

    matched = 0
    for media_id in ids:
        streams = by_media.get(media_id, {"audio": [], "sub": []})
        audio_ok = (
            not audio_lang
            or any(lang_matches(lang, audio_lang) for lang in streams["audio"])
        )
        subtitle_ok = (
            not subtitle_lang
            or subtitle_lang == "none"
            or any(lang_matches(lang, subtitle_lang) for lang in streams["sub"])
        )
        if audio_ok and subtitle_ok:
            matched += 1
    return matched, len(ids)
