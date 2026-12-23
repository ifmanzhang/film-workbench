"""Conservative subtitle matching and reusable, cancellable folder inventories."""
from __future__ import annotations

from collections import Counter
from pathlib import Path
import re
import unicodedata

from src.services.subtitle_finder import (
    SUBTITLE_EXTS, _SXXEXX_RE, _SEASON_X_EP_RE, _EP_ONLY_RE, _ZH_EP_RE,
    _episode_markers_match, _guess_lang, _sxxexx, episode_number,
)
from src.services.subprocess_runner import CommandCancelled


def source_key(path: str) -> str:
    import os
    return os.path.normcase(str(Path(path).resolve()))


def _title(stem: str) -> str:
    marker = _SXXEXX_RE.search(stem) or _SEASON_X_EP_RE.search(stem) or _EP_ONLY_RE.search(stem) or _ZH_EP_RE.search(stem)
    prefix = stem[:marker.start()] if marker else stem
    prefix = re.sub(r"^\s*\[[^]]+\]\s*", "", prefix)
    return "".join(c for c in unicodedata.normalize("NFKC", prefix).casefold() if c.isalnum())


class SubtitleIndex:
    def __init__(self, paths):
        self.paths = sorted({str(Path(p).resolve()) for p in paths})

    @classmethod
    def from_folder(cls, folder: str, *, recursive=True, cancel_cb=None):
        root = Path(folder)
        paths = []
        if root.is_dir():
            for path in (root.rglob("*") if recursive else root.iterdir()):
                if cancel_cb and cancel_cb():
                    raise CommandCancelled("字幕扫描已取消")
                if path.suffix.lower() in SUBTITLE_EXTS and path.is_file():
                    paths.append(path)
        return cls(paths)

    def candidates(self, video_path: str) -> list[dict]:
        video = Path(video_path)
        token, episode, title = _sxxexx(video.stem), episode_number(video.stem), _title(video.stem)
        results = []
        for path in self.paths:
            sub = Path(path)
            stoken, sep = _sxxexx(sub.stem), episode_number(sub.stem)
            same_episode = _episode_markers_match(token, stoken, episode, sep)
            same_stem = (episode is None and sep is None and
                         (sub.stem.casefold() == video.stem.casefold() or
                          sub.stem.casefold().startswith(video.stem.casefold() + ".")))
            if not same_episode and not same_stem:
                continue
            same_title = bool(title) and title == _title(sub.stem)
            safe = same_stem or same_title
            reason = "文件名一致" if same_stem else "剧名、集号一致" if safe else "剧名不同或缺失，需确认"
            results.append({"path": path, "language": _guess_lang(sub.stem), "track_name": sub.stem,
                            "safe": safe, "reason": reason})
        # Two editions of the same language must never be silently merged.
        counts = Counter(t["language"] for t in results if t["safe"])
        for track in results:
            if track["safe"] and counts[track["language"]] > 1:
                track["reason"] = "同语言有多个版本，需确认"
                track["safe"] = False
        return results

    def automatic(self, video_path: str) -> list[dict]:
        candidates = self.candidates(video_path)
        selected = [t for t in candidates if t["safe"]]
        uncertain = [t for t in candidates if t["reason"] == "同语言有多个版本，需确认"]
        if uncertain or (candidates and not selected):
            raise ValueError(f"{Path(video_path).name}：字幕匹配不确定，请打开「逐集确认」选择字幕")
        return [track_params(t) for t in selected]


def track_params(candidate: dict) -> dict:
    return {key: value for key, value in candidate.items() if key not in {"safe", "reason"}}


def validate_overrides(params: dict) -> None:
    overrides = params.get("subtitle_overrides", {})
    if not isinstance(overrides, dict):
        raise ValueError("逐集字幕选择必须按来源文件保存")
    keys = set()
    for source, tracks in overrides.items():
        if not isinstance(source, str) or not source.strip() or not Path(source).is_absolute():
            raise ValueError("逐集字幕选择需要完整来源路径")
        key = source_key(source)
        if key in keys:
            raise ValueError("同一来源存在重复字幕选择")
        keys.add(key)
        if not isinstance(tracks, list) or any(not isinstance(t, dict) or not isinstance(t.get("path"), str) or not t["path"].strip() for t in tracks):
            raise ValueError("逐集字幕选择需要字幕文件路径")
        paths = [source_key(t["path"]) for t in tracks]
        if len(paths) != len(set(paths)):
            raise ValueError("同一集不能重复添加同一个字幕文件")
