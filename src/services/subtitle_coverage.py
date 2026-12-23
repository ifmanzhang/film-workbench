"""Coverage helpers for subtitle folder matching."""
from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence

from src.services.subtitle_finder import find_subtitles_in_folder


SubtitleFinder = Callable[[str, str], Sequence[dict]]


def count_subtitle_matches(
    media_paths: Iterable[str],
    folder: str,
    *,
    finder: SubtitleFinder = find_subtitles_in_folder,
) -> tuple[int, int]:
    """Return ``(matched, total)`` for media paths with subtitles in ``folder``."""
    paths = list(media_paths)
    folder = (folder or "").strip()
    if not paths or not folder:
        return 0, len(paths)

    matched = 0
    for path in paths:
        if finder(path, folder):
            matched += 1
    return matched, len(paths)
