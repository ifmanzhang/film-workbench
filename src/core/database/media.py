"""media_files / media_streams 表的访问层。"""
from __future__ import annotations

import json
import sqlite3
from typing import Any


def upsert_media_file(conn: sqlite3.Connection, data: dict[str, Any]) -> int:
    conn.execute(
        """INSERT INTO media_files
               (path, title, year, media_type, duration_sec, file_size_bytes, container)
           VALUES (:path, :title, :year, :media_type, :duration_sec, :file_size_bytes, :container)
           ON CONFLICT(path) DO UPDATE SET
               duration_sec = excluded.duration_sec,
               file_size_bytes = excluded.file_size_bytes,
               container = excluded.container""",
        data
    )
    row = conn.execute(
        "SELECT id FROM media_files WHERE path = ?", (data["path"],)
    ).fetchone()
    return row["id"]


def get_all_media_files(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM media_files ORDER BY date_added DESC"
    ).fetchall()


def get_media_file_by_id(conn: sqlite3.Connection, media_id: int) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM media_files WHERE id = ?", (media_id,)
    ).fetchone()


def delete_media_file(conn: sqlite3.Connection, media_id: int) -> None:
    conn.execute("DELETE FROM media_files WHERE id = ?", (media_id,))


def insert_streams(conn: sqlite3.Connection, media_id: int,
                   streams: list[dict[str, Any]]) -> None:
    conn.execute("DELETE FROM media_streams WHERE media_id = ?", (media_id,))
    for s in streams:
        s["media_id"] = media_id
        if "raw_json" in s and not isinstance(s["raw_json"], str):
            s["raw_json"] = json.dumps(s["raw_json"], ensure_ascii=False)
        conn.execute(
            """INSERT INTO media_streams
                   (media_id, stream_index, stream_type, codec, language, title,
                    duration_sec, width, height, channels, sample_rate,
                    bit_depth, hdr_format, is_default, is_forced, raw_json)
               VALUES
                   (:media_id, :stream_index, :stream_type, :codec, :language, :title,
                    :duration_sec, :width, :height, :channels, :sample_rate,
                    :bit_depth, :hdr_format, :is_default, :is_forced, :raw_json)""",
            s
        )


def get_streams_for_media(conn: sqlite3.Connection, media_id: int) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM media_streams WHERE media_id = ? ORDER BY stream_index",
        (media_id,)
    ).fetchall()


def update_media_title(
    conn: sqlite3.Connection,
    media_id: int,
    title: str,
    tmdb_series_id: int | None = None,
) -> None:
    """更新 title 并自动把原 title 备份到 ``original_title``（仅当尚未备份时）。

    使用 ``COALESCE`` 保证：
    - 首次匹配：``original_title`` 还是 NULL，会把当前 ``title`` 存进去。
    - 重复匹配：``original_title`` 已有值，保留最早的原始名，不会被覆盖。
    """
    conn.execute(
        "UPDATE media_files "
        "SET original_title = COALESCE(original_title, title), "
        "    title = ?, "
        "    tmdb_series_id = ? "
        "WHERE id = ?",
        (title, tmdb_series_id, media_id),
    )


def revert_media_title(conn: sqlite3.Connection, media_id: int) -> bool:
    """把 title 还原到 ``original_title`` 备份。

    清空 ``original_title`` 与 ``tmdb_series_id``，等同于"从未匹配过"状态。
    返回是否真的执行了还原（若没有备份则返回 False）。
    """
    cur = conn.execute(
        "UPDATE media_files "
        "SET title = original_title, "
        "    tmdb_series_id = NULL, "
        "    original_title = NULL "
        "WHERE id = ? AND original_title IS NOT NULL",
        (media_id,),
    )
    return cur.rowcount > 0


def count_matched(conn: sqlite3.Connection, media_ids: list[int]) -> int:
    """返回 ``media_ids`` 中已经被 TMDB 匹配过（有 original_title 备份）的数量。"""
    if not media_ids:
        return 0
    placeholders = ",".join("?" * len(media_ids))
    row = conn.execute(
        f"SELECT COUNT(*) FROM media_files "
        f"WHERE id IN ({placeholders}) AND original_title IS NOT NULL",
        media_ids,
    ).fetchone()
    return row[0] if row else 0
