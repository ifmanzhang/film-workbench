"""Parse episode metadata from filenames and optionally enrich via TMDB.

Offline parsing handles two common filename styles:
  Style A:  Show Name - S01E03 - Episode Title.mkv
  Style B:  Show.Name.S01E03.Episode.Title.720p.mkv

TMDB enrichment requires an API key stored in app_settings (key: "tmdb_api_key").
"""
from __future__ import annotations
import re
from pathlib import Path

_SXXEXX_RE = re.compile(r"[Ss](\d{1,2})[Ee](\d{1,2})")

# 把 build_title 生成的 "中文剧名 S01E01 集名" 反向解析出剧名段。
_TITLE_PREFIX_RE = re.compile(r"^(.+?)\s+[Ss]\d{1,2}[Ee]\d{1,2}\b")

# Quality / release-group noise tokens to strip from embedded titles
_NOISE_RE = re.compile(
    r"\b(2160p|1080p|1080i|720p|480p|4k|uhd|bluray|blu[-_]?ray|remux|"
    r"web[-_]?dl|webrip|hdtv|dvdrip|bdrip|hdrip|hevc|h264|h265|avc|"
    r"x264|x265|av1|dts|dd5|ddp|aac|flac|truehd|atmos|ma5|dts[-_]hd|"
    r"\d{3,4}p)\b.*",
    re.I,
)


def parse_episode_info(path: str) -> dict | None:
    """Return {series, season, episode, embedded_title} or None if no SxxExx found."""
    stem = Path(path).stem
    m = _SXXEXX_RE.search(stem)
    if not m:
        return None

    season = int(m.group(1))
    episode = int(m.group(2))

    # ── series name (before SxxExx) ──────────────────────────────────────────
    prefix = stem[: m.start()]
    # Replace dots/underscores used as separators with spaces
    series = re.sub(r"[._]", " ", prefix)
    # Strip trailing separators and noise
    series = series.strip(" -").strip()
    series = re.sub(r"\s+", " ", series)

    # ── embedded episode title (after SxxExx) ─────────────────────────────────
    suffix = stem[m.end():]
    # Strip leading separators
    suffix = suffix.lstrip(" -._")
    if suffix:
        # Replace dots used as word separators
        if "." in suffix and " " not in suffix:
            suffix = suffix.replace(".", " ")
        # Remove quality/noise tokens
        suffix = _NOISE_RE.sub("", suffix).strip()
        embedded_title = suffix if suffix else None
    else:
        embedded_title = None

    return {
        "series": series,
        "season": season,
        "episode": episode,
        "embedded_title": embedded_title,
    }


def extract_series_from_title(title: str | None) -> str | None:
    """把 :func:`build_title` 生成的 "X S01E01 Y" 反向解析出剧名部分。

    若 title 不含 SxxExx，整个字符串就当作剧名返回。空 title 返回 ``None``。
    """
    if not title:
        return None
    s = title.strip()
    if not s:
        return None
    m = _TITLE_PREFIX_RE.match(s)
    if m:
        return m.group(1).strip() or None
    return s


def localize_folder_name(folder_name: str, en_series: str, zh_series: str) -> str:
    """把 ``folder_name`` 里出现的英文剧名替换为中文剧名。

    匹配多种分隔符变种：``Sample Show Name`` / ``Sample.Show.Name`` /
    ``Sample_Show_Name`` 都视为同一个剧名 token。只替换第一次出现，避免
    把出现在 release-tag 里的同名字串也一起换掉。
    """
    if not en_series or not zh_series or en_series == zh_series:
        return folder_name
    tokens = en_series.split()
    if not tokens:
        return folder_name
    # 在每个原始 token 之间允许任意数量的 . / _ / 空格 作为分隔符。
    pattern = r"(?<![A-Za-z0-9])" + r"[ ._]+".join(
        re.escape(t) for t in tokens
    ) + r"(?![A-Za-z0-9])"
    return re.sub(pattern, zh_series, folder_name, count=1, flags=re.IGNORECASE)


def build_title(info: dict, ep_name: str | None = None) -> str:
    """Construct a clean title string from parsed info + optional TMDB name."""
    s = f"S{info['season']:02d}E{info['episode']:02d}"
    name = ep_name or info.get("embedded_title") or ""
    if info["series"] and name:
        return f"{info['series']} {s} {name}"
    if info["series"]:
        return f"{info['series']} {s}"
    return s


# ── TMDB-backed matching ───────────────────────────────────────────────────────

def match_titles_tmdb(
    paths: list[str],
    api_key: str,
    language: str = "zh-CN",
    show_picker: "Callable[[str, list[dict]], dict | None] | None" = None,
) -> dict[str, str]:
    """Return {path: new_title} for files that could be matched via TMDB.

    show_picker(series_name, results) is called when multiple shows match;
    if None, the first (most popular) result is used automatically.
    """
    from src.services.tmdb import search_tv, get_episode

    results: dict[str, str] = {}
    # Cache show_id per series name to avoid repeated searches
    show_cache: dict[str, int | None] = {}

    for path in paths:
        info = parse_episode_info(path)
        if not info:
            continue
        series = info["series"]
        if series not in show_cache:
            try:
                shows = search_tv(series, api_key, language)
            except Exception:
                shows = []
            if not shows:
                show_cache[series] = None
            elif show_picker:
                chosen = show_picker(series, shows)
                show_cache[series] = chosen["id"] if chosen else None
            else:
                show_cache[series] = shows[0]["id"]

        show_id = show_cache[series]
        if show_id is None:
            continue

        try:
            ep = get_episode(show_id, info["season"], info["episode"], api_key, language)
        except Exception:
            ep = None
        if ep and ep.get("name"):
            results[path] = build_title(info, ep["name"])

    return results
