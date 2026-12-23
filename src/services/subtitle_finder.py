"""Subtitle file auto-matching for a given video file.

Matching strategy (in priority order):
  1. SxxExx token equality  (S01E03 == S01E03)
  2. Season-local episode markers (EP03 / E03 / 第03集)
  3. Filename stem containment (video stem in subtitle stem or vice-versa)

Searches in:
  - Same directory as the video
  - Subs/, Subtitles/, Sub/, subtitles/, subs/, 字幕/ subdirectories
"""
from __future__ import annotations
import re
from pathlib import Path

SUBTITLE_EXTS = {".srt", ".ass", ".ssa", ".sub", ".vtt", ".idx"}

_SXXEXX_RE = re.compile(r"[Ss](\d{1,2})[Ee](\d{1,4})(?!\d)")
_SEASON_X_EP_RE = re.compile(r"(?<![A-Za-z0-9])(\d{1,2})[xX](\d{2,4})(?![A-Za-z0-9])")
_EP_ONLY_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:ep|episode|e)[ ._-]*(\d{1,4})(?![A-Za-z0-9])",
    re.I,
)
_ZH_EP_RE = re.compile(r"第\s*(\d{1,4})\s*[集话話]")

# Language hints in filenames → ISO 639-2
_LANG_RULES: list[tuple[re.Pattern, str]] = [
    (re.compile(r"\b(zh[-_]?CN|chs|sc|simplified|简体|简中)\b", re.I), "chi"),
    (re.compile(r"\b(zh[-_]?TW|cht|tc|traditional|繁体|繁中)\b", re.I), "chi"),
    (re.compile(r"\b(zh|chi|chinese|中文)\b", re.I), "chi"),
    (re.compile(r"\b(en|eng|english)\b", re.I), "eng"),
    (re.compile(r"\b(ja|jpn|japanese|日本語)\b", re.I), "jpn"),
    (re.compile(r"\b(ko|kor|korean|한국어)\b", re.I), "kor"),
    (re.compile(r"\b(fr|fra|french|français)\b", re.I), "fra"),
    (re.compile(r"\b(de|deu|german|deutsch)\b", re.I), "deu"),
    (re.compile(r"\b(it|ita|italian|italiano)\b", re.I), "ita"),
    (re.compile(r"\b(es|spa|spanish|español)\b", re.I), "spa"),
]

_SUB_DIRS = ("Subs", "Subtitles", "Sub", "subtitles", "subs", "字幕")


def _sxxexx(name: str) -> str | None:
    """Return normalised SxxExx token or None."""
    m = _SXXEXX_RE.search(name) or _SEASON_X_EP_RE.search(name)
    return f"S{int(m.group(1)):02d}E{int(m.group(2)):02d}" if m else None


def episode_number(name: str) -> int | None:
    """Return an episode number from SxxExx/1x02/EPxx/第xx集 markers."""
    m = _SXXEXX_RE.search(name) or _SEASON_X_EP_RE.search(name)
    if m:
        return int(m.group(2))
    m = _EP_ONLY_RE.search(name)
    if m:
        return int(m.group(1))
    m = _ZH_EP_RE.search(name)
    if m:
        return int(m.group(1))
    return None


def _episode_markers_match(
    video_token: str | None,
    subtitle_token: str | None,
    video_ep: int | None,
    subtitle_ep: int | None,
) -> bool:
    """Match strong SxxExx tokens first, then season-local episode markers."""
    if video_token and subtitle_token:
        return video_token == subtitle_token
    if video_ep is not None and subtitle_ep is not None:
        return video_ep == subtitle_ep
    return False


def _guess_lang(stem: str) -> str:
    for pat, code in _LANG_RULES:
        if pat.search(stem):
            return code
    return "und"


def find_subtitles(video_path: str) -> list[dict]:
    """Return list of dicts {path, language, track_name} for matching subtitle files."""
    from src.services.subtitle_matching import SubtitleIndex, track_params
    video = Path(video_path)
    v_token = _sxxexx(video.stem)
    v_ep = episode_number(video.stem)
    v_stem = video.stem.lower()

    dirs: list[Path] = [video.parent]
    for d in _SUB_DIRS:
        candidate = video.parent / d
        if candidate.is_dir():
            dirs.append(candidate)

    results: list[dict] = []
    seen: set[str] = set()

    for search_dir in dirs:
        try:
            entries = list(search_dir.iterdir())
        except PermissionError:
            continue
        for f in entries:
            if f.suffix.lower() not in SUBTITLE_EXTS:
                continue
            key = str(f.resolve())
            if key in seen:
                continue

            f_token = _sxxexx(f.stem)
            f_ep = episode_number(f.stem)
            matched = False

            # Priority 1: episode marker match
            if _episode_markers_match(v_token, f_token, v_ep, f_ep):
                matched = True
            # Priority 2: stem containment (no SxxExx in either name)
            elif not v_token and not f_token and v_ep is None and f_ep is None:
                if v_stem in f.stem.lower() or f.stem.lower() in v_stem:
                    matched = True

            if matched:
                seen.add(key)
                results.append({
                    "path": str(f),
                    "language": _guess_lang(f.stem),
                    "track_name": f.stem,
                })

    candidates = SubtitleIndex(t["path"] for t in results).candidates(video_path)
    return [track_params(t) for t in candidates if t["safe"]]


def find_subtitles_in_folder(
    video_path: str, folder: str, *, recursive: bool = True
) -> list[dict]:
    """在 ``folder`` 下按集数标记找该视频对应的字幕文件。

    用于"批量处理多集"场景：用户为整季 / 整剧指定一个字幕目录，dispatcher
    在 dispatch 每个 media_id 时用本函数为它单独匹配字幕。

    优先级：
      1. SxxExx token 完全一致（最常用：S01E03 → S01E03 字幕）
      2. 季内集数标记一致（EP03 / E03 / 第03集）
      3. 同 stem 包含（视频名是字幕名的子串或反之）
    """
    video = Path(video_path)
    v_token = _sxxexx(video.stem)
    v_ep = episode_number(video.stem)
    v_stem = video.stem.lower()

    folder_path = Path(folder)
    if not folder_path.is_dir():
        return []

    iterator = folder_path.rglob("*") if recursive else folder_path.iterdir()

    results: list[dict] = []
    seen: set[str] = set()
    for f in iterator:
        if not f.is_file() or f.suffix.lower() not in SUBTITLE_EXTS:
            continue
        key = str(f.resolve())
        if key in seen:
            continue

        f_token = _sxxexx(f.stem)
        f_ep = episode_number(f.stem)
        matched = False
        if _episode_markers_match(v_token, f_token, v_ep, f_ep):
            matched = True
        elif not v_token and not f_token and v_ep is None and f_ep is None:
            if v_stem in f.stem.lower() or f.stem.lower() in v_stem:
                matched = True

        if matched:
            seen.add(key)
            results.append({
                "path": str(f),
                "language": _guess_lang(f.stem),
                "track_name": f.stem,
            })

    from src.services.subtitle_matching import SubtitleIndex, track_params
    candidates = SubtitleIndex(t["path"] for t in results).candidates(video_path)
    return [track_params(t) for t in candidates if t["safe"]]
