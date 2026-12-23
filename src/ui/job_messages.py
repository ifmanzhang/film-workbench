"""Small formatting helpers for job status messages."""
from __future__ import annotations

from pathlib import PureWindowsPath


def _display_name(path: str) -> str:
    value = (path or "").strip()
    if not value:
        return ""
    return PureWindowsPath(value).name or value


def format_job_finished_message(job_id: int, output_path: str) -> str:
    """Return the status-bar message for a completed job."""
    name = _display_name(output_path)
    if name:
        return f"任务 #{job_id} 完成 → {name}"
    return f"任务 #{job_id} 完成（无输出文件）"
