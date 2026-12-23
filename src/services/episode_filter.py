"""Inclusive episode-range filtering without expanding ranges into large lists."""
from __future__ import annotations

import re
from pathlib import Path

from src.services.subtitle_finder import episode_number


def parse_episode_ranges(text: str) -> tuple[tuple[int, int], ...]:
    if not isinstance(text, str) or len(text) > 256:
        raise ValueError("集数范围过长（最多 256 字符）")
    if not text.strip():
        return ()
    ranges = []
    for part in text.replace("，", ",").split(","):
        match = re.fullmatch(r"\s*([0-9]{1,4})\s*(?:-\s*([0-9]{1,4})\s*)?", part)
        if not match:
            raise ValueError("集数格式无效，例如 1-5,8,12")
        start = int(match.group(1))
        end = int(match.group(2)) if match.group(2) is not None else start
        if start > end:
            raise ValueError("集数范围的起点不能大于终点")
        ranges.append((start, end))
    merged = []
    for start, end in sorted(ranges):
        if merged and start <= merged[-1][1] + 1:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return tuple(merged)


def matches_episode(row: dict, ranges: tuple[tuple[int, int], ...]) -> bool:
    if not ranges:
        return True
    episode = episode_number(Path(row.get("path") or "").name)
    if episode is None:
        episode = episode_number(row.get("title") or "")
    return episode is not None and any(start <= episode <= end for start, end in ranges)
