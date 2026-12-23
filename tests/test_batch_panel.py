from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


class BatchPanelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PyQt6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def test_incremental_model_keeps_persistent_indices_and_lookup(self):
        from PyQt6.QtCore import QPersistentModelIndex
        from PyQt6.QtTest import QSignalSpy
        from src.ui.panels.job_panel.model import JobModel
        model = JobModel()
        resets = QSignalSpy(model.modelReset)
        model.load([{"id": 2}, {"id": 1}])
        original = QPersistentModelIndex(model.index(1, 0))
        model.insert_top({"id": 3})
        model.update_row(1, progress=25)
        self.assertEqual(original.row(), 2)
        model.load([{"id": 1, "progress": 25}, {"id": 3}])
        self.assertTrue(original.isValid())
        self.assertEqual(original.row(), 0)
        self.assertEqual(model._index_by_id, {1: 0, 3: 1})
        self.assertEqual(len(resets), 0)

    def test_native_icons_have_visible_enabled_and_muted_disabled_states(self):
        from PyQt6.QtGui import QIcon
        from PyQt6.QtWidgets import QStyle
        from src.ui.icons import standard_icon
        icon = standard_icon(QStyle.StandardPixmap.SP_MediaPlay)
        for mode, expected in ((QIcon.Mode.Normal, 216), (QIcon.Mode.Disabled, 98)):
            img = icon.pixmap(32, 32, mode).toImage()
            pixels = [img.pixelColor(x, y) for x in range(img.width()) for y in range(img.height())]
            opaque = [p for p in pixels if p.alpha() > 200]
            self.assertTrue(opaque)
            self.assertTrue(all(abs(p.red() - expected) < 2 for p in opaque))

    def test_migration_backfills_legacy_batch_and_retry_snapshots(self):
        from src.core.database import init_db, get_connection
        with tempfile.TemporaryDirectory(prefix="film_batch_migration_") as directory:
            db = Path(directory) / "film.db"
            init_db(db)
            conn = get_connection(db)
            conn.execute("DROP INDEX jobs_retry_parent")
            conn.execute("ALTER TABLE processing_jobs DROP COLUMN retry_of")
            conn.execute("ALTER TABLE media_files DROP COLUMN scan_fingerprint")
            conn.execute("ALTER TABLE media_files DROP COLUMN scan_probe_version")
            conn.execute("DELETE FROM schema_migrations WHERE version>=6")
            conn.execute("INSERT INTO processing_jobs(id,operation,params) VALUES (1,'remux','{\"_batch_id\":\"legacy\"}')")
            conn.execute("INSERT INTO processing_jobs(id,operation,params) VALUES (2,'remux','{\"_batch_id\":\"legacy\",\"_retry_of\":1}')")
            conn.commit()
            conn.close()
            init_db(db)
            init_db(db)
            conn = get_connection(db)
            try:
                self.assertEqual(tuple(conn.execute("SELECT batch_id,retry_of FROM processing_jobs WHERE id=2").fetchone()), ("legacy", 1))
            finally:
                conn.close()

    def test_batch_filter_retry_and_source_result_locations(self):
        from src.core.database import init_db, get_connection, create_job
        from src.ui.panels.job_panel.panel import JobPanel
        from PyQt6.QtCore import QUrl
        with tempfile.TemporaryDirectory(prefix="film_batch_panel_") as directory:
            root = Path(directory)
            init_db(root / "film.db")
            conn = get_connection(root / "film.db")
            panel = JobPanel()
            try:
                source, output = root / "source.mkv", root / "result.mkv"
                source.write_bytes(b"synthetic")
                output.write_bytes(b"synthetic output")
                conn.execute("INSERT INTO media_files(id,path) VALUES (1,?)", (str(source),))
                for batch in ("a", "b"):
                    jid = create_job(conn, dict(file_id=1, operation="remux", params='{"_batch_id":"' + batch + '"}',
                        command="[]", overwrite_mode="keep_original", input_fingerprint="", input_fingerprint_method=""))
                    conn.execute("UPDATE processing_jobs SET status='error',output_path=? WHERE id=?", (str(output), jid))
                conn.commit()
                panel.set_connection(conn)
                self.assertFalse(panel._start_all_btn.isEnabled())
                self.assertFalse(panel._cancel_all_btn.isEnabled())
                self.assertTrue(panel._clear_btn.isEnabled())
                panel.set_paused(True)
                self.assertTrue(panel._start_all_btn.isEnabled())
                panel._batch_filter.setCurrentIndex(panel._batch_filter.findData("a"))
                self.assertEqual(panel._model.rowCount(), 1)
                panel._table.selectRow(0)
                callback = mock.Mock()
                panel.set_retry_failed_callback(callback)
                panel._retry_failed_btn.click()
                callback.assert_called_once_with("a")
                self.assertTrue(panel._file_path_btn.isEnabled())
                self.assertTrue(panel._output_path_btn.isEnabled())
                with mock.patch("src.ui.panels.job_panel.panel.QDesktopServices.openUrl", return_value=True) as opened:
                    panel._output_path_btn.click()
                    opened.assert_called_once_with(QUrl.fromLocalFile(str(root)))
                panel._state_filter.setCurrentIndex(panel._state_filter.findData("done"))
                self.assertEqual(panel._model.rowCount(), 0)
                self.assertFalse(panel._output_path_btn.isEnabled())
            finally:
                panel.close()
                conn.close()
