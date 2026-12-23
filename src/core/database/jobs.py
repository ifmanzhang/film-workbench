"""processing_jobs 表的访问层。"""
from __future__ import annotations

import sqlite3
import json
from typing import Any


INTERRUPTED_JOB_MESSAGE = "上次运行被应用退出中断，已恢复为等待中。"


def create_job(conn: sqlite3.Connection, data: dict[str, Any]) -> int:
    data = dict(data)
    try:
        params = json.loads(data.get("params") or "{}")
        params = params if isinstance(params, dict) else {}
    except (ValueError, TypeError):
        params = {}
    data["batch_id"] = params.get("_batch_id") or data.get("batch_id")
    data["retry_of"] = params.get("_retry_of") or data.get("retry_of")
    cur = conn.execute(
        """INSERT INTO processing_jobs
               (file_id, operation, params, command, overwrite_mode,
                input_fingerprint, input_fingerprint_method, batch_id, retry_of)
           VALUES
               (:file_id, :operation, :params, :command, :overwrite_mode,
                :input_fingerprint, :input_fingerprint_method, :batch_id, :retry_of)""",
        data
    )
    return cur.lastrowid


def failed_leaf_jobs(conn: sqlite3.Connection, batch_id: str | None = None) -> list[int]:
    """Exclude superseded failures so repeated clicks cannot duplicate retries."""
    return [row[0] for row in conn.execute(
        "SELECT j.id FROM processing_jobs j WHERE j.status='error' "
        "AND (? IS NULL OR COALESCE(j.batch_id,'')=?) "
        "AND NOT EXISTS(SELECT 1 FROM processing_jobs c WHERE c.retry_of=j.id) ORDER BY j.id",
        (batch_id, batch_id))]


def update_job_status(conn: sqlite3.Connection, job_id: int,
                      status: str, progress: float = 0.0,
                      error_msg: str | None = None) -> None:
    if status == "running":
        conn.execute(
            "UPDATE processing_jobs SET status=?, progress=?,"
            " started_at=CURRENT_TIMESTAMP, finished_at=NULL, output_path=NULL,"
            " error_msg=NULL"
            " WHERE id=?",
            (status, progress, job_id)
        )
    elif status in ("done", "error", "cancelled"):
        conn.execute(
            "UPDATE processing_jobs SET status=?, progress=?, error_msg=?,"
            " finished_at=CURRENT_TIMESTAMP WHERE id=?",
            (status, progress, error_msg, job_id)
        )
    else:
        conn.execute(
            "UPDATE processing_jobs SET status=?, progress=? WHERE id=?",
            (status, progress, job_id)
        )


def get_pending_jobs(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM processing_jobs WHERE status = 'pending' ORDER BY created_at"
    ).fetchall()


def get_jobs_by_status(conn: sqlite3.Connection, status: str) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM processing_jobs WHERE status = ? ORDER BY id", (status,)
    ).fetchall()


def recover_interrupted_jobs(conn: sqlite3.Connection) -> int:
    """Return stale running jobs to a restartable state after app startup."""
    cur = conn.execute(
        """UPDATE processing_jobs
           SET status='pending', progress=0, started_at=NULL, finished_at=NULL,
               output_path=NULL, error_msg=?
           WHERE status='running'""",
        (INTERRUPTED_JOB_MESSAGE,),
    )
    return max(0, cur.rowcount)


def delete_job(conn: sqlite3.Connection, job_id: int) -> None:
    conn.execute("DELETE FROM processing_jobs WHERE id=?", (job_id,))
