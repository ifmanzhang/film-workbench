from __future__ import annotations
import json
import sqlite3
import time
import traceback
from pathlib import Path

from PyQt6.QtCore import QObject, QRunnable, QThreadPool, QTimer, pyqtSignal

from src.core.database import (
    DB_PATH, get_connection, transaction,
    update_job_status, get_setting,
)
from src.processors.base import ProcessorCancelled
from src.services.file_fingerprint import ensure_input_unchanged
from src.services.resource_budget import RESOURCE_BUDGET, processor_resources
from src.services.safe_output import (
    reserve_output_path, release_output_path, partial_path,
    validate_output, commit_output, cleanup_partial,
)


class JobSignals(QObject):
    job_started = pyqtSignal(int)
    progress_updated = pyqtSignal(int, float)    # job_id, percent 0-100
    log_line = pyqtSignal(int, str)              # job_id, line
    job_finished = pyqtSignal(int, str)          # job_id, output_path
    job_failed = pyqtSignal(int, str)            # job_id, error_msg
    job_cancelled = pyqtSignal(int)              # job_id


class JobWorker(QRunnable):
    def __init__(self, job_id: int, processor, output_dir: str,
                 output_stem: str = "") -> None:
        super().__init__()
        self.job_id = job_id
        self._processor = processor
        self._output_dir = output_dir
        self._output_stem = output_stem   # custom filename stem (without extension)
        self._partial_output: Path | None = None
        self._final_output: Path | None = None
        self._reserved_output: Path | None = None
        self._cancel_requested = False
        self._resource_lease = None
        self.signals = JobSignals()
        self.setAutoDelete(True)

    def run(self) -> None:
        conn = None
        log_file = None
        outcome, message, completed_output = "error", "任务未完成", ""
        log_path = DB_PATH.parent / "logs" / f"{self.job_id}.log"

        def _log(line: str) -> None:
            if log_file is not None:
                try:
                    log_file.write(line + "\n")
                    log_file.flush()
                except OSError:
                    pass
            self.signals.log_line.emit(self.job_id, line)

        try:
            conn = get_connection()
            conn.execute("PRAGMA busy_timeout=30000")
            log_path.parent.mkdir(exist_ok=True)
            log_file = open(log_path, "w", encoding="utf-8", errors="replace")
            self._raise_if_cancelled()
            with transaction(conn):
                update_job_status(conn, self.job_id, "running")
                conn.execute(
                    "UPDATE processing_jobs SET log_path=? WHERE id=?",
                    (str(log_path), self.job_id)
                )

            self.signals.job_started.emit(self.job_id)
            output_path = self._run_processor(_log)
            output_mode = getattr(self._processor, "output_mode", "file")

            # Validate — derive ffprobe from the same directory as ffmpeg
            if output_mode == "file":
                _ffmpeg = get_setting(conn, "ffmpeg_path") or ""
                if _ffmpeg:
                    _parent = Path(_ffmpeg).parent
                    _ffprobe = _parent / "ffprobe.exe"
                    if not _ffprobe.exists():
                        _ffprobe = _parent / "ffprobe"
                    ffprobe = str(_ffprobe) if _ffprobe.exists() else "ffprobe"
                else:
                    ffprobe = "ffprobe"
                ok, err = validate_output(output_path, ffprobe)
                self._raise_if_cancelled()
                if not ok:
                    raise RuntimeError(f"输出校验失败：{err}")
                if getattr(self._processor, "processing_plan", None) is not None:
                    from src.processors.planned import validate
                    report = validate(self._processor, output_path)
                    if report:
                        _log("VERIFIED: " + json.dumps(report, ensure_ascii=False))
                self._raise_if_cancelled()

            # Obtain the database write lock before publishing a validated file.
            with transaction(conn, immediate=True):
                self._raise_if_cancelled()
                row = conn.execute(
                    "SELECT * FROM processing_jobs WHERE id=?", (self.job_id,)
                ).fetchone()
                hook = getattr(self._processor, "on_success", None)
                if hook:
                    hook(conn, row)
                if output_mode == "file":
                    output_path = self._commit_validated_output(output_path)
                conn.execute(
                    "UPDATE processing_jobs SET output_path=?, status='done', progress=100,"
                    " finished_at=CURRENT_TIMESTAMP WHERE id=?",
                    (str(output_path) if output_path else "", self.job_id)
                )
            outcome = "done"
            completed_output = str(output_path) if output_path else ""

        except ProcessorCancelled as exc:
            msg = str(exc) or "已取消"
            _log(f"CANCELLED: {msg}")
            outcome = "cancelled"
            message = self._store_failure(conn, outcome, msg, _log)
        except Exception as exc:
            msg = str(exc)
            _log(f"ERROR: {msg}")
            _log(traceback.format_exc())
            message = self._store_failure(conn, "error", msg, _log)
        finally:
            try:
                self._cleanup_resources(_log)
                if log_file is not None:
                    try:
                        log_file.close()
                    except OSError:
                        pass
                if conn is not None:
                    conn.close()
            finally:
                if self._resource_lease is not None:
                    self._resource_lease.release()
                    self._resource_lease = None

        if outcome == "done":
            self.signals.job_finished.emit(self.job_id, completed_output)
        elif outcome == "cancelled":
            self.signals.job_cancelled.emit(self.job_id)
        else:
            self.signals.job_failed.emit(self.job_id, message)

    def _store_failure(self, conn, status, message, log_cb) -> str:
        if conn is not None:
            try:
                with transaction(conn):
                    update_job_status(conn, self.job_id, status, error_msg=message)
            except Exception as exc:
                message += f"；任务状态保存失败：{exc}"
                log_cb(message)
        return message

    def _run_processor(self, log_cb) -> Path | None:
        """Run the processor, managing the partial/final path lifecycle."""
        self._raise_if_cancelled()
        conn = get_connection()
        try:
            row = conn.execute(
                "SELECT * FROM processing_jobs WHERE id=?", (self.job_id,)
            ).fetchone()
            if row is None:
                raise RuntimeError(f"任务 #{self.job_id} 不存在或已被删除")
            media = conn.execute(
                "SELECT path FROM media_files WHERE id=?", (row["file_id"],)
            ).fetchone()
            if media is None:
                raise RuntimeError(f"任务 #{self.job_id} 的源媒体记录不存在")
            input_path = media["path"]
            ensure_input_unchanged(
                input_path,
                row["input_fingerprint"] or "",
                row["input_fingerprint_method"] or "",
            )
        finally:
            conn.close()

        self._raise_if_cancelled()

        output_mode = getattr(self._processor, "output_mode", "file")
        if output_mode == "in_place":
            self._processor.run(log_cb=log_cb)
            return Path(input_path)
        if output_mode == "no_visual_output":
            self._processor.run(log_cb=log_cb)
            return None

        stem = self._output_stem or Path(input_path).stem
        out_dir = Path(self._output_dir) if self._output_dir else Path(input_path).parent / "processed"
        final = reserve_output_path(out_dir, stem, ".mkv")
        part = partial_path(final)
        self._final_output = final
        self._partial_output = part
        self._reserved_output = final

        # Inject output path into processor
        self._processor.output_path = str(part)

        progress_conn = get_connection()
        try:
            progress_conn.execute("PRAGMA busy_timeout=100")
            last_write = -float("inf")

            def _progress(pct: float) -> None:
                nonlocal last_write
                self._raise_if_cancelled()
                now = time.monotonic()
                if now - last_write >= 0.5:
                    last_write = now
                    try:
                        with transaction(progress_conn):
                            progress_conn.execute(
                                "UPDATE processing_jobs SET progress=? WHERE id=?",
                                (pct, self.job_id)
                            )
                    except sqlite3.OperationalError as exc:
                        code = getattr(exc, "sqlite_errorcode", 0) & 0xff
                        if code not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                            raise
                self.signals.progress_updated.emit(self.job_id, pct)

            self._raise_if_cancelled()
            self._processor.run(progress_cb=_progress, log_cb=log_cb)
        finally:
            progress_conn.close()

        if not Path(str(part)).exists():
            # Allow a custom processor that deliberately wrote its final path.
            if final.exists():
                return final
            raise RuntimeError("处理完成但未找到输出文件")

        return part

    def _commit_validated_output(self, output_path: Path) -> Path:
        """Publish a validated partial without exposing invalid final files."""
        if (
            self._partial_output is not None
            and self._final_output is not None
            and output_path == self._partial_output
        ):
            commit_output(self._partial_output, self._final_output)
            self._partial_output = None
            return self._final_output
        return output_path

    def _cleanup_resources(self, log_cb) -> None:
        """Best-effort cleanup that never hides the job's primary outcome."""
        cleanup = getattr(self._processor, "cleanup", None)
        if cleanup:
            try:
                cleanup()
            except Exception as exc:
                log_cb(f"WARNING: 处理器临时资源清理失败：{exc}")
        if self._partial_output is not None:
            cleanup_partial(self._partial_output)
            self._partial_output = None
        if self._reserved_output is not None:
            release_output_path(self._reserved_output)
            self._reserved_output = None

    def cancel(self) -> None:
        self._cancel_requested = True
        self._processor.cancel()

    def _raise_if_cancelled(self) -> None:
        if self._cancel_requested:
            raise ProcessorCancelled("已取消")


class JobQueue(QObject):
    """Keep waiting jobs outside QThreadPool so dispatch can be paused."""

    job_started = pyqtSignal(int)
    paused_changed = pyqtSignal(bool)
    job_finished = pyqtSignal(int, str)
    job_failed = pyqtSignal(int, str)
    job_cancelled = pyqtSignal(int)
    progress_updated = pyqtSignal(int, float)
    log_line = pyqtSignal(int, str)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._pool = QThreadPool(self)
        self._workers: dict[int, JobWorker] = {}
        self._pending: dict[int, JobWorker] = {}
        self._max_workers = self._pool.maxThreadCount()
        self._paused = False
        self._shutting_down = False
        self._pump_timer = QTimer(self)
        self._pump_timer.setInterval(100)
        self._pump_timer.timeout.connect(self._pump)

    def set_max_workers(self, n: int) -> None:
        self._max_workers = max(1, n)
        self._pool.setMaxThreadCount(self._max_workers)
        RESOURCE_BUDGET.set_cpu_capacity(self._max_workers)
        self._pump()

    @property
    def is_paused(self) -> bool:
        return self._paused

    def set_paused(self, paused: bool) -> None:
        if self._paused != paused:
            self._paused = paused
            self.paused_changed.emit(paused)
        self._pump()

    def submit(self, job_id: int, processor, output_dir: str = "",
               output_stem: str = "") -> bool:
        if self._shutting_down:
            raise RuntimeError("任务队列正在关闭，不能提交新任务")
        if self.contains(job_id):
            return False
        worker = JobWorker(job_id, processor, output_dir, output_stem)
        worker.signals.job_started.connect(self.job_started)
        worker.signals.job_finished.connect(self._on_finished)
        worker.signals.job_failed.connect(self._on_failed)
        worker.signals.job_cancelled.connect(self._on_cancelled)
        worker.signals.progress_updated.connect(self.progress_updated)
        worker.signals.log_line.connect(self.log_line)
        self._pending[job_id] = worker
        self._pump()
        return True

    def _pump(self) -> None:
        while not self._paused and not self._shutting_down and self._pending and len(self._workers) < self._max_workers:
            admitted = None
            for job_id, worker in self._pending.items():
                lease = RESOURCE_BUDGET.try_acquire(processor_resources(worker._processor))
                if lease is not None:
                    admitted = (job_id, worker, lease)
                    break
            if admitted is None:
                break
            job_id, worker, worker._resource_lease = admitted
            self._pending.pop(job_id)
            self._workers[job_id] = worker
            self._pool.start(worker)
        if self._pending and not self._paused and not self._shutting_down:
            self._pump_timer.start()
        else:
            self._pump_timer.stop()

    def cancel(self, job_id: int) -> None:
        if job_id in self._pending:
            worker = self._pending.pop(job_id)
            worker.cancel()
            self._workers[job_id] = worker
            # Run only the cancelled worker's status/cleanup path, even paused.
            self._pool.start(worker)
            return
        if job_id in self._workers:
            self._workers[job_id].cancel()

    def cancel_all(self) -> None:
        for jid in list(self._workers) + list(self._pending):
            self.cancel(jid)

    def contains(self, job_id: int) -> bool:
        return job_id in self._workers or job_id in self._pending

    def pending_count(self) -> int:
        return len(self._pending)

    def is_running(self, job_id: int) -> bool:
        return job_id in self._workers

    def active_count(self) -> int:
        return len(self._workers)

    def begin_shutdown(self) -> None:
        """Stop accepting submissions and request cancellation without waiting."""
        self._shutting_down = True
        self._pump_timer.stop()
        self.cancel_all()

    def is_idle(self) -> bool:
        """Return whether this queue's private thread pool has stopped."""
        return not self._pending and self._pool.activeThreadCount() == 0

    def shutdown(self, timeout_ms: int = 5000) -> bool:
        """Stop accepting work, cancel active jobs, and wait for this pool only."""
        self.begin_shutdown()
        finished = self._pool.waitForDone(max(0, timeout_ms))
        if finished:
            self._workers.clear()
        return finished

    def _on_finished(self, job_id: int, out: str) -> None:
        self._workers.pop(job_id, None)
        self.job_finished.emit(job_id, out)
        self._pump()

    def _on_failed(self, job_id: int, msg: str) -> None:
        self._workers.pop(job_id, None)
        self.job_failed.emit(job_id, msg)
        self._pump()

    def _on_cancelled(self, job_id: int) -> None:
        self._workers.pop(job_id, None)
        self.job_cancelled.emit(job_id)
        self._pump()
