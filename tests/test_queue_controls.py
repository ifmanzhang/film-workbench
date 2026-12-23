from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


class ControlledProcessor:
    output_mode = "no_visual_output"

    def __init__(self):
        self.started = threading.Event()
        self.release = threading.Event()
        self.cleanup_started = threading.Event()
        self.cleanup_release = threading.Event()
        self.cleanup_release.set()
        self.cleaned = False
        self.cancelled = False

    def run(self, **_kwargs):
        from src.processors.base import ProcessorCancelled

        self.started.set()
        assert self.release.wait(5), "Test processor was not released"
        if self.cancelled:
            raise ProcessorCancelled("Test cancellation")

    def cancel(self):
        self.cancelled = True

    def cleanup(self):
        self.cleanup_started.set()
        assert self.cleanup_release.wait(5), "Test cleanup was not released"
        self.cleaned = True

    def build_cmd(self):
        return ["test-only-processor"]


class QueueControlTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            from PyQt6.QtWidgets import QApplication
        except ModuleNotFoundError:
            raise unittest.SkipTest("PyQt6 is not installed")
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        from src.core.database import get_connection, init_db
        from src.core.job_queue import JobQueue
        from src.ui.controllers.job_dispatcher import JobDispatcher

        self.tmp = tempfile.TemporaryDirectory(prefix="film_queue_controls_")
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "film.db"
        init_db(self.path)
        self.conn = get_connection(self.path)
        self.addCleanup(self.conn.close)
        self.source = Path(self.tmp.name) / "source.mkv"
        self.source.write_bytes(b"small synthetic unit fixture")
        self.conn.execute("INSERT INTO media_files(id,path,title) VALUES (1,?,?)", (str(self.source), "Original title"))
        self.conn.commit()
        for patcher in (
            mock.patch("src.core.job_queue.DB_PATH", self.path),
            mock.patch("src.core.job_queue.get_connection", side_effect=lambda: get_connection(self.path)),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.queue = JobQueue()
        self.queue.set_max_workers(1)
        self.processors = []
        self.addCleanup(self._stop_queue)
        self.panel = mock.Mock()
        self.status = mock.Mock()
        self.dispatcher = JobDispatcher(None, self.conn, self.queue, self.panel, self.status)

    def _wait(self, condition):
        from PyQt6.QtTest import QTest

        deadline = time.monotonic() + 6
        while not condition() and time.monotonic() < deadline:
            self.app.processEvents()
            QTest.qWait(5)
        self.assertTrue(condition(), "Timed out waiting for test worker")

    def _stop_queue(self):
        self.queue.begin_shutdown()
        for processor in self.processors:
            processor.release.set()
            processor.cleanup_release.set()
        self._wait(lambda: self.queue.is_idle() and self.queue.active_count() == 0)
        self.assertTrue(self.queue.shutdown())

    def _processor(self, ready=False):
        processor = ControlledProcessor()
        if ready:
            processor.release.set()
        self.processors.append(processor)
        return processor

    def _job(self, status="pending", params=None):
        from src.core.database import create_job
        from src.services.file_fingerprint import fingerprint

        value, method = fingerprint(str(self.source))
        jid = create_job(self.conn, dict(
            file_id=1, operation="transcode", params=json.dumps(params or {"codec": "libx265", "cq": 26}),
            command='["test-command"]', overwrite_mode="keep_original",
            input_fingerprint=value, input_fingerprint_method=method,
        ))
        self.conn.execute("UPDATE processing_jobs SET status=? WHERE id=?", (status, jid))
        self.conn.commit()
        return jid

    def _row(self, jid):
        row = self.conn.execute("SELECT * FROM processing_jobs WHERE id=?", (jid,)).fetchone()
        return dict(row) if row else None

    def test_bluray_submission_is_linked_to_disc_not_selected_file(self):
        self.queue.set_paused(True)
        disc = Path(self.tmp.name) / "Test.Disc" / "BDMV"
        disc.mkdir(parents=True)
        params = {"bdmv_dir": str(disc), "selected_playlist": {"duration_sec": 5}}
        with mock.patch.object(self.dispatcher, "_build_processor", return_value=self._processor()):
            jid = self.dispatcher.dispatch(1, "remux_bluray", params)
        row = self.conn.execute("SELECT m.* FROM media_files m JOIN processing_jobs j ON j.file_id=m.id WHERE j.id=?", (jid,)).fetchone()
        self.assertEqual(Path(row["path"]), disc.resolve())
        self.assertEqual(row["title"], "Test.Disc")
        self.assertEqual(row["duration_sec"], 5)
        self.assertNotEqual(row["id"], 1)
        self.assertEqual(Path(self.panel.add_job.call_args.args[0]["file_path"]), disc.resolve())

    def test_invalid_bluray_submission_does_not_create_media_or_jobs(self):
        disc = Path(self.tmp.name) / "Disc"
        disc.mkdir()
        with mock.patch.object(self.dispatcher, "_build_processor", return_value=None):
            self.assertIsNone(self.dispatcher.dispatch(0, "remux_bluray", {"bdmv_dir": str(disc)}))
        self.assertEqual(self.conn.execute("SELECT count(*) FROM media_files").fetchone()[0], 1)
        self.assertEqual(self.conn.execute("SELECT count(*) FROM processing_jobs").fetchone()[0], 0)

    def test_pause_stops_existing_backlog_after_current_job_finishes(self):
        first, second = self._job(), self._job()
        p1, p2 = self._processor(), self._processor(ready=True)
        self.queue.submit(first, p1)
        self.queue.submit(second, p2)
        self._wait(p1.started.is_set)
        self.queue.set_paused(True)
        p1.release.set()
        self._wait(lambda: not self.queue.contains(first))
        self.assertFalse(p2.started.is_set())
        self.assertEqual(self.queue.pending_count(), 1)
        self.assertEqual(self._row(first)["status"], "done")
        self.assertEqual(self._row(second)["status"], "pending")
        self.queue.set_paused(False)
        self._wait(lambda: not self.queue.contains(second))
        self.assertEqual(self._row(second)["status"], "done")

    def test_resource_waiting_job_stays_pending_and_resumes_on_timer(self):
        from src.services.resource_budget import ResourceBudget
        from src.services.processing_plan import compile_plan
        budget = ResourceBudget(cpu=1)
        lease = budget.acquire_preview({"cpu", "gpu"}, lambda: False)
        self.addCleanup(lease.release)
        with mock.patch("src.core.job_queue.RESOURCE_BUDGET", budget):
            jid = self._job()
            processor = self._processor(ready=True)
            processor.processing_plan = compile_plan("transcode", {"codec": "hevc_nvenc"})
            self.queue.submit(jid, processor)
            self.assertEqual(self._row(jid)["status"], "pending")
            self.assertFalse(processor.started.is_set())
            self.assertTrue(self.queue._pump_timer.isActive())
            lease.release()
            self._wait(lambda: not self.queue.contains(jid))
            self.assertEqual(self._row(jid)["status"], "done")
            self.assertFalse(any(budget.active.values()))
            self.assertFalse(self.queue._pump_timer.isActive())

    def test_cancelling_resource_waiting_job_does_not_run_processor(self):
        from src.services.resource_budget import ResourceBudget
        from src.services.processing_plan import compile_plan
        budget = ResourceBudget(cpu=1)
        lease = budget.acquire_preview({"cpu"}, lambda: False)
        self.addCleanup(lease.release)
        with mock.patch("src.core.job_queue.RESOURCE_BUDGET", budget):
            jid = self._job()
            processor = self._processor(ready=True)
            processor.processing_plan = compile_plan("transcode", {"codec": "libx265"})
            self.queue.submit(jid, processor)
            self.queue.cancel(jid)
            self._wait(lambda: not self.queue.contains(jid))
            self.assertEqual(self._row(jid)["status"], "cancelled")
            self.assertFalse(processor.started.is_set())
            self.assertEqual(budget.active["cpu"], 1)

    def test_cancel_waiting_job_while_paused_runs_cleanup_not_processor(self):
        jid = self._job()
        processor = self._processor()
        self.queue.set_paused(True)
        self.queue.submit(jid, processor)
        self.assertEqual(self.queue.active_count(), 0)
        self.queue.cancel(jid)
        self._wait(lambda: not self.queue.contains(jid))
        self.assertEqual(self._row(jid)["status"], "cancelled")
        self.assertTrue(processor.cleaned)
        self.assertFalse(processor.started.is_set())

    def test_duplicate_submit_keeps_original_worker(self):
        jid = self._job()
        first, second = self._processor(), self._processor()
        self.queue.set_paused(True)
        self.assertTrue(self.queue.submit(jid, first))
        self.assertFalse(self.queue.submit(jid, second))
        self.assertIs(self.queue._pending[jid]._processor, first)

    def test_delete_waits_for_cleanup_and_preserves_source(self):
        jid = self._job()
        processor = self._processor()
        processor.cleanup_release.clear()
        self.queue.submit(jid, processor)
        self._wait(processor.started.is_set)
        self.dispatcher.delete_job(jid)
        processor.release.set()
        self._wait(processor.cleanup_started.is_set)
        self.assertIsNotNone(self._row(jid))
        self.assertIn(jid, self.dispatcher._deleting)
        processor.cleanup_release.set()
        self._wait(lambda: self._row(jid) is None)
        self.assertTrue(processor.cleaned)
        self.assertTrue(self.source.exists())

    def test_delete_all_only_removes_snapshot_not_later_submission(self):
        from PyQt6.QtWidgets import QMessageBox

        first, waiting = self._job(), self._job()
        processor = self._processor()
        self.queue.submit(first, processor)
        self._wait(processor.started.is_set)
        with mock.patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
            self.dispatcher.delete_all()
        self.assertIsNone(self._row(waiting))
        later = self._job()
        self.assertIsNotNone(self._row(first))
        processor.release.set()
        self._wait(lambda: self._row(first) is None)
        self.assertIsNotNone(self._row(later))

    def test_clear_finished_waits_for_worker_cleanup(self):
        jid = self._job()
        processor = self._processor(ready=True)
        processor.cleanup_release.clear()
        self.queue.submit(jid, processor)
        self._wait(processor.cleanup_started.is_set)
        self.assertEqual(self._row(jid)["status"], "done")
        self.dispatcher.clear_finished()
        self.assertIsNotNone(self._row(jid))
        processor.cleanup_release.set()
        self._wait(lambda: self._row(jid) is None)

    def test_cancel_all_includes_database_only_pending_jobs(self):
        jid = self._job()
        self.dispatcher.cancel_all()
        self.assertEqual(self._row(jid)["status"], "cancelled")

    def test_failed_delete_rolls_back_records_and_restores_row_actions(self):
        from src.core.database import delete_job
        from src.ui.panels.job_panel.panel import JobPanel

        ids = [self._job("error"), self._job("cancelled")]
        panel = JobPanel()
        self.addCleanup(panel.deleteLater)
        panel.set_connection(self.conn)
        self.dispatcher._job_panel = panel
        calls = 0

        def fail_second_delete(conn, job_id):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise sqlite3.OperationalError("test-only write failure")
            delete_job(conn, job_id)

        with mock.patch("src.ui.controllers.job_dispatcher.delete_job", side_effect=fail_second_delete):
            self.dispatcher.clear_finished()
        self.assertTrue(all(self._row(jid) is not None for jid in ids))
        self.assertFalse(self.dispatcher._deleting)
        self.assertFalse(panel._deleting)
        self.assertEqual({panel._model.status_at(i) for i in range(2)}, {"error", "cancelled"})
        self.assertIn("test-only write failure", self.status.showMessage.call_args.args[0])
        self.dispatcher.clear_finished()
        self.assertTrue(all(self._row(jid) is None for jid in ids))

    def test_retry_preserves_history_fingerprint_and_existing_output(self):
        jid = self._job("error")
        output = Path(self.tmp.name) / "old-output.mkv"
        output.write_bytes(b"retained output")
        self.conn.execute(
            "UPDATE processing_jobs SET error_msg='old failure',log_path='old.log',output_path=?,progress=42 WHERE id=?",
            (str(output), jid),
        )
        self.conn.commit()
        original = self._row(jid)
        self.dispatcher.set_paused(True)
        new_id = self.dispatcher.retry_job(jid)
        self.assertNotEqual(jid, new_id)
        self.assertEqual(self._row(jid), original)
        retry = self._row(new_id)
        self.assertEqual(retry["status"], "pending")
        self.assertEqual(retry["input_fingerprint"], original["input_fingerprint"])
        self.assertEqual(json.loads(retry["params"])["_retry_of"], jid)
        self.assertIsNone(retry["log_path"])
        self.assertEqual(output.read_bytes(), b"retained output")
        processor = self._processor(ready=True)
        with mock.patch.object(self.dispatcher, "_build_processor", return_value=processor):
            self.dispatcher.set_paused(False)
        self._wait(lambda: not self.queue.contains(new_id))
        self.assertEqual(self._row(new_id)["status"], "done")
        self.assertEqual(self._row(jid), original)

    def test_retry_rejects_changed_input_using_original_fingerprint(self):
        jid = self._job("cancelled")
        self.source.write_bytes(b"source changed after the original attempt")
        processor = self._processor(ready=True)
        with mock.patch.object(self.dispatcher, "_build_processor", return_value=processor):
            new_id = self.dispatcher.retry_job(jid)
        self._wait(lambda: not self.queue.contains(new_id))
        self.assertEqual(self._row(new_id)["status"], "error")
        self.assertFalse(processor.started.is_set())
        self.assertEqual(self._row(jid)["status"], "cancelled")

    def test_retry_is_not_available_for_done_or_pending_jobs(self):
        for status in ("done", "pending", "running"):
            self.assertIsNone(self.dispatcher.retry_job(self._job(status)))

    def test_failed_batch_retry_only_clones_latest_errors_in_that_batch(self):
        self.dispatcher.set_paused(True)
        a = self._job("error", {"_batch_id": "batch-a"})
        cancelled = self._job("cancelled", {"_batch_id": "batch-a"})
        self._job("done", {"_batch_id": "batch-a"})
        b = self._job("error", {"_batch_id": "batch-b"})
        result = self.dispatcher.retry_failed("batch-a")
        self.assertEqual(len(result), 1)
        retry = self._row(result[0])
        self.assertEqual((retry["batch_id"], retry["retry_of"]), ("batch-a", a))
        self.assertEqual(self.dispatcher.retry_failed("batch-a"), [])
        self.assertIsNone(self.dispatcher.retry_job(a))
        self.assertEqual(self._row(b)["status"], "error")
        self.assertEqual(self._row(cancelled)["status"], "cancelled")
        self.conn.execute("UPDATE processing_jobs SET status='error' WHERE id=?", (result[0],))
        self.conn.commit()
        next_attempt = self.dispatcher.retry_failed("batch-a")
        self.assertEqual(self._row(next_attempt[0])["retry_of"], result[0])

    def test_deleting_original_keeps_retry_and_snapshot(self):
        self.dispatcher.set_paused(True)
        original = self._job("error")
        retry = self.dispatcher.retry_job(original)
        self.dispatcher.delete_job(original)
        self.assertIsNone(self._row(original))
        self.assertIsNone(self._row(retry)["retry_of"])
        self.assertEqual(json.loads(self._row(retry)["params"])["_retry_of"], original)

    def test_dispatch_stores_output_routing_for_later_start(self):
        from src.core.database import set_setting

        fake_queue = mock.Mock(is_paused=True)
        fake_queue.contains.return_value = False
        self.dispatcher._job_queue = fake_queue
        processor = mock.Mock(output_mode="file")
        processor.build_cmd.return_value = ["fake-command"]
        params = {"codec": "libx265", "cq": 26, "preview_start": 1}
        with mock.patch.object(self.dispatcher, "_build_processor", return_value=processor):
            self.dispatcher.dispatch(1, "transcode", params)
            job_id = fake_queue.submit.call_args.args[0]
            output_args = fake_queue.submit.call_args.args[2:]
            set_setting(self.conn, "output_dir", str(Path(self.tmp.name) / "changed-root"))
            self.conn.execute("UPDATE media_files SET title='changed-title'")
            self.conn.commit()
            fake_queue.is_paused = False
            self.dispatcher.start_pending(job_id)
        self.assertEqual(fake_queue.submit.call_args.args[2:], output_args)
        self.assertEqual(Path(output_args[0]).name, "preview")
        self.assertNotIn("_job_output", params)

    def test_start_malformed_job_records_error(self):
        jid = self._job()
        self.conn.execute("UPDATE processing_jobs SET params='[1]' WHERE id=?", (jid,))
        self.conn.commit()
        self.dispatcher.start_pending(jid)
        self.assertEqual(self._row(jid)["status"], "error")

    def test_bluray_playlist_roundtrips_as_json_without_reopening_picker(self):
        from dataclasses import asdict
        from src.services.mpls_parser import MplsInfo

        selected = MplsInfo("disc/BDMV/PLAYLIST/00001.mpls", 3.0, ["00001.m2ts"], 1)
        params = {"bdmv_dir": "disc", "selected_playlist": asdict(selected)}
        with mock.patch.object(self.dispatcher, "_find_bluray_playlists") as picker:
            processor = self.dispatcher._build_processor("remux_bluray", json.loads(json.dumps(params)), str(self.source), {"duration_sec": 3})
        picker.assert_not_called()
        self.assertEqual(processor.playlist, selected)


if __name__ == "__main__":
    unittest.main()
