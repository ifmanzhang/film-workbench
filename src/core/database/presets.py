"""presets 表的访问层（处理预设的增删改查）。"""
from __future__ import annotations

import sqlite3


def save_preset(conn: sqlite3.Connection, name: str, operation: str, params: str) -> None:
    conn.execute(
        """INSERT INTO presets (name, operation, params)
           VALUES (?, ?, ?)
           ON CONFLICT(name) DO UPDATE SET
               operation  = excluded.operation,
               params     = excluded.params,
               updated_at = CURRENT_TIMESTAMP""",
        (name, operation, params)
    )


def get_presets(conn: sqlite3.Connection, operation: str | None) -> list[sqlite3.Row]:
    if operation is None:
        return conn.execute(
            "SELECT * FROM presets ORDER BY updated_at DESC"
        ).fetchall()
    return conn.execute(
        "SELECT * FROM presets WHERE operation = ? ORDER BY updated_at DESC",
        (operation,)
    ).fetchall()


def delete_preset(conn: sqlite3.Connection, name: str) -> None:
    conn.execute("DELETE FROM presets WHERE name = ?", (name,))
