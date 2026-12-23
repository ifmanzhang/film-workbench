"""DB connection, schema definition and migrations.

Single source of truth for: ``DB_PATH``, the table CREATE statements, the
``get_connection`` / ``transaction`` helpers, and the ``init_db`` entry point
that callers run once on startup.
"""
from __future__ import annotations

import sqlite3
import os
from pathlib import Path
from contextlib import contextmanager

DB_PATH = Path(
    os.environ.get("FILM_DB_PATH")
    or Path(__file__).parent.parent.parent.parent / "film.db"
)

SCHEMA_VERSION = 7

_CREATE_SCHEMA_MIGRATIONS = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY,
    applied_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
)
"""

_CREATE_MEDIA_FILES = """
CREATE TABLE IF NOT EXISTS media_files (
    id INTEGER PRIMARY KEY,
    path TEXT UNIQUE NOT NULL,
    title TEXT,
    year INTEGER,
    media_type TEXT,
    duration_sec REAL,
    file_size_bytes INTEGER,
    container TEXT,
    date_added TIMESTAMP DEFAULT CURRENT_TIMESTAMP
)
"""

_CREATE_MEDIA_STREAMS = """
CREATE TABLE IF NOT EXISTS media_streams (
    id INTEGER PRIMARY KEY,
    media_id INTEGER NOT NULL REFERENCES media_files(id) ON DELETE CASCADE,
    stream_index INTEGER,
    stream_type TEXT,
    codec TEXT,
    language TEXT,
    title TEXT,
    duration_sec REAL,
    width INTEGER,
    height INTEGER,
    channels INTEGER,
    sample_rate INTEGER,
    bit_depth INTEGER,
    hdr_format TEXT,
    is_default INTEGER DEFAULT 0,
    is_forced INTEGER DEFAULT 0,
    raw_json TEXT
)
"""

_CREATE_PROCESSING_JOBS = """
CREATE TABLE IF NOT EXISTS processing_jobs (
    id INTEGER PRIMARY KEY,
    file_id INTEGER REFERENCES media_files(id),
    operation TEXT NOT NULL,
    params TEXT,
    command TEXT,
    status TEXT DEFAULT 'pending',
    progress REAL DEFAULT 0,
    output_path TEXT,
    log_path TEXT,
    error_msg TEXT,
    input_fingerprint TEXT,
    input_fingerprint_method TEXT DEFAULT 'size_mtime_head64k',
    output_fingerprint TEXT,
    overwrite_mode TEXT DEFAULT 'keep_original',
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    started_at TIMESTAMP,
    finished_at TIMESTAMP
)
"""

_CREATE_APP_SETTINGS = """
CREATE TABLE IF NOT EXISTS app_settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
)
"""

_DEFAULT_SETTINGS = {
    "ffmpeg_path": "",
    "mkvmerge_path": "",
    "mkvpropedit_path": "",
    "output_dir": "",
    "max_workers": "2",
    "use_gpu": "1",
    "default_hevc_nvenc_cq": "26",
    "default_x265_crf": "26",
    "default_av1_nvenc_cq": "28",
    "jellyfin_media_dir": "",
    "av1_nvenc_available": "unknown",
    "tmdb_api_key": "",
    "tmdb_language": "zh-CN",
    "nlmeans_opencl_ok": "0",
    "vspipe_path": "",
    "vspipe_ok": "0",
    "vs_source_filter": "",
    "vs_bm3d_ok": "0",
    "vs_bm3dcuda_ok": "0",
    "vs_knlm_ok": "0",
    "vs_mv_ok": "0",
}


def get_connection(path: Path = DB_PATH) -> sqlite3.Connection:
    conn = sqlite3.connect(str(path))
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA journal_mode = WAL")
        return conn
    except Exception:
        conn.close()
        raise


@contextmanager
def transaction(conn: sqlite3.Connection, *, immediate: bool = False):
    try:
        if immediate:
            conn.execute("BEGIN IMMEDIATE")
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def init_db(path: Path = DB_PATH) -> None:
    conn = get_connection(path)
    with transaction(conn):
        conn.execute(_CREATE_SCHEMA_MIGRATIONS)
        conn.execute(_CREATE_MEDIA_FILES)
        conn.execute(_CREATE_MEDIA_STREAMS)
        conn.execute(_CREATE_PROCESSING_JOBS)
        conn.execute(_CREATE_APP_SETTINGS)

        # Seed defaults on fresh install (version 1 not yet applied)
        v1 = conn.execute(
            "SELECT version FROM schema_migrations WHERE version = 1"
        ).fetchone()
        if v1 is None:
            conn.execute("INSERT INTO schema_migrations (version) VALUES (1)")
            for key, value in _DEFAULT_SETTINGS.items():
                conn.execute(
                    "INSERT OR IGNORE INTO app_settings (key, value) VALUES (?, ?)",
                    (key, value)
                )

        # Incremental migrations
        _run_migrations(conn)
    conn.close()


def _run_migrations(conn: sqlite3.Connection) -> None:
    current = conn.execute(
        "SELECT MAX(version) FROM schema_migrations"
    ).fetchone()[0] or 0

    if current < 2:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS presets (
                id         INTEGER PRIMARY KEY,
                name       TEXT UNIQUE NOT NULL,
                operation  TEXT NOT NULL,
                params     TEXT NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        try:
            conn.execute("ALTER TABLE processing_jobs ADD COLUMN batch_id TEXT")
        except Exception:
            pass  # column already exists (re-run)
        conn.execute("INSERT OR IGNORE INTO schema_migrations (version) VALUES (2)")

    if current < 3:
        for col in ("tmdb_id INTEGER", "tmdb_series_id INTEGER"):
            try:
                conn.execute(f"ALTER TABLE media_files ADD COLUMN {col}")
            except Exception:
                pass
        conn.execute("INSERT OR IGNORE INTO schema_migrations (version) VALUES (3)")

    if current < 4:
        for key, val in {
            "nlmeans_opencl_ok": "0",
            "vspipe_path": "",
            "vspipe_ok": "0",
            "vs_source_filter": "",
            "vs_bm3d_ok": "0",
            "vs_bm3dcuda_ok": "0",
            "vs_knlm_ok": "0",
            "vs_mv_ok": "0",
        }.items():
            conn.execute(
                "INSERT OR IGNORE INTO app_settings (key, value) VALUES (?, ?)",
                (key, val),
            )
        conn.execute("INSERT OR IGNORE INTO schema_migrations (version) VALUES (4)")

    if current < 5:
        # 备份 TMDB 匹配前的原始 title，方便撤回。
        try:
            conn.execute("ALTER TABLE media_files ADD COLUMN original_title TEXT")
        except Exception:
            pass
        conn.execute("INSERT OR IGNORE INTO schema_migrations (version) VALUES (5)")

    if current < 6:
        import json
        conn.execute("ALTER TABLE processing_jobs ADD COLUMN retry_of INTEGER REFERENCES processing_jobs(id) ON DELETE SET NULL")
        for row in conn.execute("SELECT id, params FROM processing_jobs").fetchall():
            try:
                params = json.loads(row["params"] or "{}")
                if not isinstance(params, dict):
                    continue
            except (ValueError, TypeError):
                continue
            batch, parent = params.get("_batch_id"), params.get("_retry_of")
            if isinstance(batch, str) and batch:
                conn.execute("UPDATE processing_jobs SET batch_id=? WHERE id=? AND batch_id IS NULL", (batch, row["id"]))
            if type(parent) is int and parent < row["id"]:
                conn.execute("UPDATE processing_jobs SET retry_of=(SELECT id FROM processing_jobs WHERE id=?) WHERE id=?", (parent, row["id"]))
        conn.execute("CREATE INDEX IF NOT EXISTS jobs_batch_status ON processing_jobs(batch_id, status, id)")
        conn.execute("CREATE INDEX IF NOT EXISTS jobs_retry_parent ON processing_jobs(retry_of)")
        conn.execute("INSERT INTO schema_migrations (version) VALUES (6)")

    if current < 7:
        conn.execute("ALTER TABLE media_files ADD COLUMN scan_fingerprint TEXT")
        conn.execute("ALTER TABLE media_files ADD COLUMN scan_probe_version INTEGER")
        conn.execute("CREATE INDEX IF NOT EXISTS streams_media_type ON media_streams(media_id, stream_type)")
        conn.execute("INSERT INTO schema_migrations (version) VALUES (7)")

    conn.commit()
