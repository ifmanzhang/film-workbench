import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from src.core.database import get_connection, init_db
from src.core.job_queue import JobWorker
from src.processors.base import BaseProcessor, ProcessorCancelled
from src.services.safe_output import release_output_path, reserve_output_path
from src.services.subprocess_runner import terminate_and_wait


class SmallProcessor(BaseProcessor):
    def __init__(self, callback=None):
        super().__init__()
        self.callback = callback
        self.output_path = ""
        self.cleaned = False

    def build_cmd(self):
        return [sys.executable, "-u", "-c", "import time; print('50', flush=True); time.sleep(30)"]

    def _parse_progress(self, line):
        return float(line)

    def run(self, progress_cb=None, log_cb=None):
        Path(self.output_path).write_bytes(b"disposable unit-test output")
        if self.callback:
            self.callback(progress_cb)

    def cleanup(self):
        self.cleaned = True


class JobFailureTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="film_queue_unit_")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.db = self.root / "film.db"
        self.source = self.root / "source.mkv"
        self.source.write_bytes(b"disposable input")
        self.connections = []
        self.addCleanup(lambda: [conn.close() for conn in self.connections])
        init_db(self.db)
        conn = self.connect()
        with conn:
            conn.execute("INSERT INTO media_files (id,path) VALUES (1,?)", (str(self.source),))
            conn.execute("INSERT INTO processing_jobs (id,file_id,operation,status) VALUES (1,1,'transcode','pending')")
        conn.close()
        self.patches = patch.multiple("src.core.job_queue", DB_PATH=self.db, get_connection=self.connect)
        self.patches.start()
        self.addCleanup(self.patches.stop)

    def connect(self):
        conn = get_connection(self.db)
        self.connections.append(conn)
        conn.execute("PRAGMA busy_timeout=50")
        return conn

    def row(self):
        conn = self.connect()
        try:
            return dict(conn.execute("SELECT * FROM processing_jobs WHERE id=1").fetchone())
        finally:
            conn.close()

    def test_progress_write_lock_does_not_fail_completed_work(self):
        observed = []
        def held_write_lock(progress):
            blocker = self.connect()
            try:
                blocker.execute("BEGIN IMMEDIATE")
                progress(25)
                observed.append("continued")
            finally:
                blocker.rollback()
                blocker.close()
        worker = JobWorker(1, SmallProcessor(held_write_lock), str(self.root), "result")
        with patch("src.core.job_queue.validate_output", return_value=(True, "")):
            worker.run()
        self.assertEqual(self.row()["status"], "done")
        self.assertEqual(observed, ["continued"])
        self.assertEqual(self.row()["progress"], 100)

    def test_callback_failure_reaps_real_child_before_returning(self):
        for callback_name in ("progress_cb", "log_cb"):
            with self.subTest(callback=callback_name):
                processor = SmallProcessor()
                children = []
                launch = subprocess.Popen
                def capture(*args, **kwargs):
                    child = launch(*args, **kwargs)
                    children.append(child)
                    return child
                def fail(value):
                    if value == 50 or value == "50":
                        raise OSError("callback write failed")
                try:
                    with patch("src.processors.base.subprocess.Popen", side_effect=capture):
                        with self.assertRaisesRegex(OSError, "callback write failed"):
                            BaseProcessor.run(processor, **{callback_name: fail})
                    self.assertIsNone(processor._proc)
                    self.assertEqual(len(children), 1)
                    self.assertIsNotNone(children[0].poll())
                finally:
                    for child in children:
                        terminate_and_wait(child)
                        child.stdout.close()

    def test_status_write_failure_still_emits_terminal_signal_after_cleanup(self):
        conn = self.connect()
        with conn:
            conn.execute("CREATE TRIGGER reject_error BEFORE UPDATE OF status ON processing_jobs "
                         "WHEN NEW.status='error' BEGIN SELECT RAISE(FAIL, 'status storage failed'); END")
        conn.close()
        def fail(_progress):
            raise RuntimeError("encoder failed")
        processor = SmallProcessor(fail)
        worker = JobWorker(1, processor, str(self.root), "result")
        observations = []
        worker.signals.job_failed.connect(lambda _jid, message: observations.append(
            (message, processor.cleaned, (self.root / "result.partial.mkv").exists())))
        worker.run()
        self.assertEqual(len(observations), 1)
        self.assertIn("encoder failed", observations[0][0])
        self.assertIn("status storage failed", observations[0][0])
        self.assertEqual(observations[0][1:], (True, False))
        path = reserve_output_path(self.root, "result", ".mkv")
        try:
            self.assertEqual(path, self.root / "result.mkv")
        finally:
            release_output_path(path)

    def test_final_write_lock_is_acquired_before_publishing_file(self):
        observations = []
        timer = None
        blocker = sqlite3.connect(self.db, check_same_thread=False)
        def validate(*_args):
            nonlocal timer
            blocker.execute("BEGIN IMMEDIATE")
            def release():
                observations.append((self.root / "result.mkv").exists())
                blocker.rollback()
            timer = threading.Timer(0.25, release)
            timer.start()
            return True, ""
        try:
            worker = JobWorker(1, SmallProcessor(), str(self.root), "result")
            with patch("src.core.job_queue.validate_output", side_effect=validate):
                worker.run()
        finally:
            if timer:
                timer.join()
            blocker.close()
        self.assertEqual(observations, [False])
        self.assertEqual(self.row()["status"], "done")

    def test_cancellation_signal_follows_file_cleanup(self):
        def cancel(_progress):
            raise ProcessorCancelled("cancelled")
        processor = SmallProcessor(cancel)
        worker = JobWorker(1, processor, str(self.root), "result")
        observations = []
        worker.signals.job_cancelled.connect(lambda _jid: observations.append(
            (processor.cleaned, (self.root / "result.partial.mkv").exists())))
        worker.run()
        self.assertEqual(observations, [(True, False)])
        self.assertEqual(self.row()["status"], "cancelled")

    def test_connection_setup_failure_closes_connection(self):
        conn = Mock()
        conn.execute.side_effect = sqlite3.OperationalError("setup failed")
        with patch("src.core.database.schema.sqlite3.connect", return_value=conn):
            with self.assertRaisesRegex(sqlite3.OperationalError, "setup failed"):
                get_connection(self.db)
        conn.close.assert_called_once()

    def test_progress_database_errors_other_than_busy_are_not_ignored(self):
        def fail_progress(progress):
            for conn in self.connections:
                try:
                    conn.set_authorizer(lambda action, table, column, *_args: sqlite3.SQLITE_DENY
                                        if action == sqlite3.SQLITE_UPDATE and column == "progress"
                                        else sqlite3.SQLITE_OK)
                except sqlite3.ProgrammingError:
                    pass
            try:
                progress(50)
            finally:
                for conn in self.connections:
                    try:
                        conn.set_authorizer(None)
                    except sqlite3.ProgrammingError:
                        pass
        worker = JobWorker(1, SmallProcessor(fail_progress), str(self.root), "result")
        worker.run()
        self.assertEqual(self.row()["status"], "error")
        self.assertFalse((self.root / "result.partial.mkv").exists())
        self.assertFalse((self.root / "result.mkv").exists())

    def test_connection_open_failure_does_not_escape_the_queue(self):
        processor = SmallProcessor()
        worker = JobWorker(1, processor, str(self.root), "result")
        errors = []
        worker.signals.job_failed.connect(lambda _jid, message: errors.append(message))
        with patch("src.core.job_queue.get_connection", side_effect=sqlite3.OperationalError("database unavailable")):
            worker.run()
        self.assertTrue(processor.cleaned)
        self.assertEqual(errors, ["database unavailable"])
