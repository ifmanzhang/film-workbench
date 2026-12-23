"""Background worker that resolves episode titles via TMDB."""
from __future__ import annotations

from PyQt6.QtCore import QThread, pyqtSignal


class EpisodeMatchWorker(QThread):
    """Match episode titles via TMDB for a list of media_ids."""
    result = pyqtSignal(dict)   # {media_id: new_title}
    error  = pyqtSignal(str)
    cancelled = pyqtSignal()

    def __init__(
        self,
        media_ids: list[int],
        conn_path: str,
        api_key: str,
        language: str,
        show_ids: dict,         # shared series-name → tmdb_id cache (pre-filled)
        show_zh_names: dict | None = None,  # series → 本地化剧名（持久共享）
    ) -> None:
        super().__init__()
        self._media_ids = media_ids
        self._conn_path = conn_path
        self._api_key = api_key
        self._language = language
        self._show_ids = show_ids  # {series_name: tmdb_id | None}
        # 这个 cache 必须持久共享，否则同一剧集二次匹配时 _show_ids 命中
        # 跳过 TMDB 调用，但本地化剧名丢失，回退到文件名解析的英文 series。
        self._show_zh_names = show_zh_names if show_zh_names is not None else {}

    def _stop_if_requested(self) -> bool:
        if not self.isInterruptionRequested():
            return False
        self.cancelled.emit()
        return True

    def run(self) -> None:
        import sqlite3 as _sqlite3
        from src.services.episode_matcher import parse_episode_info, build_title
        from src.services.tmdb import search_tv, get_season, get_localized_show_name

        if self._stop_if_requested():
            return

        conn = _sqlite3.connect(self._conn_path)
        conn.row_factory = _sqlite3.Row
        titles: dict[int, str] = {}

        # Group by show + season to minimise API calls (one /season call per season)
        season_cache: dict[tuple, dict] = {}  # (show_id, season) → {ep: name}
        show_zh_names = self._show_zh_names

        try:
            for mid in self._media_ids:
                if self._stop_if_requested():
                    return
                row = conn.execute(
                    "SELECT path FROM media_files WHERE id=?", (mid,)
                ).fetchone()
                if not row:
                    continue
                info = parse_episode_info(row["path"])
                if not info:
                    continue
                series  = info["series"]
                season  = info["season"]
                episode = info["episode"]

                # show_id 缓存命中但本地化剧名缺失时，仍需补查一次 TMDB
                need_lookup = (
                    series not in self._show_ids
                    or (self._show_ids.get(series) is not None
                        and series not in show_zh_names)
                )
                if need_lookup:
                    # Transport failures propagate without caching a false miss.
                    shows = search_tv(series, self._api_key, self._language)
                    if self._stop_if_requested():
                        return
                    if shows:
                        show_id_local = shows[0]["id"]
                        self._show_ids[series] = show_id_local
                        preferred = (shows[0].get("name") or "").strip()
                        original = (shows[0].get("original_name") or "").strip()
                        # 当前语言已本地化（name 不等于 original_name）则直接采用；
                        # 否则去 translations 找一个真本地化的中文剧名。
                        if preferred and preferred != original:
                            show_zh_names[series] = preferred
                        else:
                            localized = get_localized_show_name(
                                show_id_local, self._api_key,
                                preferred_language=self._language,
                                original_name=original,
                            )
                            if self._stop_if_requested():
                                return
                            show_zh_names[series] = (
                                localized or preferred or original
                            )
                    else:
                        self._show_ids[series] = None
                    if self._stop_if_requested():
                        return

                show_id = self._show_ids.get(series)
                if show_id is None:
                    continue

                key = (show_id, season)
                if key not in season_cache:
                    sdata = get_season(show_id, season, self._api_key, self._language) or {}
                    if self._stop_if_requested():
                        return
                    ep_map = {
                        ep["episode_number"]: ep["name"]
                        for ep in (sdata.get("episodes") or [])
                        if ep.get("name")
                    }
                    season_cache[key] = ep_map

                ep_name = season_cache[key].get(episode)
                if ep_name:
                    # 把 TMDB 的中文剧名覆盖到 info["series"]，让 build_title
                    # 生成 "中文剧名 S01E01 中文集名" 而不是英文剧名 + 中文集名。
                    info_zh = dict(info)
                    info_zh["series"] = show_zh_names.get(series, info["series"])
                    titles[mid] = build_title(info_zh, ep_name)

        except Exception as e:
            if self._stop_if_requested():
                return
            self.error.emit(str(e))
            return
        finally:
            conn.close()

        if not self._stop_if_requested():
            self.result.emit(titles)
