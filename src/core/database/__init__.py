"""数据库子包：重导出全部符号以兼容旧的 ``from src.core.database import X`` 用法。

模块边界：
- :mod:`.schema`   — 连接、事务、表结构、迁移
- :mod:`.settings` — app_settings 键值对
- :mod:`.media`    — media_files / media_streams
- :mod:`.jobs`     — processing_jobs
- :mod:`.presets`  — presets
"""
from __future__ import annotations

from .schema import (
    DB_PATH,
    SCHEMA_VERSION,
    get_connection,
    transaction,
    init_db,
)
from .settings import get_setting, set_setting
from .media import (
    upsert_media_file,
    get_all_media_files,
    get_media_file_by_id,
    delete_media_file,
    insert_streams,
    get_streams_for_media,
    update_media_title,
    revert_media_title,
    count_matched,
)
from .jobs import (
    create_job,
    update_job_status,
    get_pending_jobs,
    get_jobs_by_status,
    recover_interrupted_jobs,
    delete_job,
)
from .presets import save_preset, get_presets, delete_preset

__all__ = [
    # schema
    "DB_PATH",
    "SCHEMA_VERSION",
    "get_connection",
    "transaction",
    "init_db",
    # settings
    "get_setting",
    "set_setting",
    # media
    "upsert_media_file",
    "get_all_media_files",
    "get_media_file_by_id",
    "delete_media_file",
    "insert_streams",
    "get_streams_for_media",
    "update_media_title",
    "revert_media_title",
    "count_matched",
    # jobs
    "create_job",
    "update_job_status",
    "get_pending_jobs",
    "get_jobs_by_status",
    "recover_interrupted_jobs",
    "delete_job",
    # presets
    "save_preset",
    "get_presets",
    "delete_preset",
]
