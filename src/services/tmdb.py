"""Minimal TMDB v3 API client using only stdlib urllib."""
from __future__ import annotations
import json
import urllib.parse
import urllib.request
from urllib.error import URLError, HTTPError

TMDB_BASE = "https://api.themoviedb.org/3"
_TIMEOUT = 10


def _get(endpoint: str, params: dict) -> dict:
    qs = urllib.parse.urlencode(params)
    url = f"{TMDB_BASE}/{endpoint}?{qs}"
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=_TIMEOUT) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except HTTPError as e:
        raise RuntimeError(f"TMDB HTTP {e.code}: {e.reason}") from e
    except URLError as e:
        raise RuntimeError(f"TMDB 网络错误: {e.reason}") from e


def search_tv(query: str, api_key: str, language: str = "zh-CN") -> list[dict]:
    """Search for TV shows; returns list sorted by popularity (descending)."""
    data = _get("search/tv", {"query": query, "language": language, "api_key": api_key})
    results = data.get("results", [])
    results.sort(key=lambda x: x.get("popularity", 0), reverse=True)
    return results


def get_episode(
    show_id: int, season: int, episode: int, api_key: str, language: str = "zh-CN"
) -> dict | None:
    """Fetch single episode details; returns None on 404."""
    try:
        return _get(
            f"tv/{show_id}/season/{season}/episode/{episode}",
            {"language": language, "api_key": api_key},
        )
    except RuntimeError as e:
        if "404" in str(e):
            return None
        raise


def get_season(
    show_id: int, season: int, api_key: str, language: str = "zh-CN"
) -> dict | None:
    """Fetch full season details (all episodes in one request)."""
    try:
        return _get(
            f"tv/{show_id}/season/{season}",
            {"language": language, "api_key": api_key},
        )
    except RuntimeError as e:
        if "404" in str(e):
            return None
        raise


# zh-CN 缺失剧名时按顺序回退尝试的本地化区域。优先简中变体，再退到日文（剧/动漫
# 在日本通常有正式发行译名），最后才是英文。
_ZH_FALLBACK_LANGS = ("zh-CN", "zh-TW", "zh-HK", "zh-SG", "ja")


def get_localized_show_name(
    show_id: int, api_key: str, preferred_language: str = "zh-CN",
    original_name: str = "",
) -> str:
    """从 TMDB translations 中挑一个真正本地化过的剧名。

    很多剧在 ``zh-CN`` 没有维护中文译名（TMDB 回退到英文 original_name），
    但 ``zh-TW`` / ``zh-HK`` 已有繁体译名。本函数先按 preferred_language 试，
    若拿到的就是 original_name（=未本地化），再依次回退到其他中文区域。
    都失败时返回空字符串，由调用方决定 fallback 策略。
    """
    try:
        data = _get(f"tv/{show_id}/translations", {"api_key": api_key})
    except Exception:
        return ""
    translations = {
        f"{t.get('iso_639_1','')}-{t.get('iso_3166_1','')}": (t.get("data", {}) or {})
        for t in (data.get("translations") or [])
    }
    # TMDB translations 用 (lang, country) 组合 key，例如 zh-TW、zh-HK。
    # preferred 先尝试，再退到通用 _ZH_FALLBACK_LANGS。
    tried: list[str] = []
    candidates = [preferred_language] + [
        l for l in _ZH_FALLBACK_LANGS if l != preferred_language
    ]
    for lang in candidates:
        if "-" in lang:
            iso639, iso3166 = lang.split("-", 1)
            key = f"{iso639}-{iso3166}"
        else:
            key = f"{lang}-"
        tdata = translations.get(key)
        if not tdata:
            # 容错：有些 translations 项的 country 大小写不一致
            for k, v in translations.items():
                if k.lower() == key.lower():
                    tdata = v
                    break
        if not tdata:
            continue
        name = (tdata.get("name") or "").strip()
        tried.append(f"{key}={name!r}")
        if name and name != original_name:
            return name
    return ""
