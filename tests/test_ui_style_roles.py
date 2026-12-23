from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PyQt6.QtWidgets import QApplication, QLabel  # noqa: E402

    from src.ui.style_roles import (  # noqa: E402
        set_field_label,
        set_hint_label,
        set_status_label,
    )

    HAS_QT = True
except ModuleNotFoundError as exc:
    if exc.name != "PyQt6":
        raise
    QApplication = None
    QLabel = None
    HAS_QT = False


_APP = None


def _ensure_app() -> None:
    global _APP
    if QApplication is None:
        return
    _APP = QApplication.instance()
    if _APP is None:
        _APP = QApplication([])


class UIStyleRoleTests(unittest.TestCase):
    def setUp(self) -> None:
        if not HAS_QT:
            self.skipTest("PyQt6 is not installed in this Python environment")
        _ensure_app()

    def test_preview_fit_follows_resize_but_explicit_zoom_is_retained(self):
        from PyQt6.QtGui import QPixmap
        from src.ui.widgets import _SyncView

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "frame.png"
            pixmap = QPixmap(640, 360)
            pixmap.fill()
            pixmap.save(str(path))
            view = _SyncView()
            try:
                view.resize(640, 400)
                view.show()
                view.set_image(str(path))
                QApplication.processEvents()
                before = view.transform().m11()
                view.resize(320, 220)
                QApplication.processEvents()
                self.assertLess(view.transform().m11(), before)
                self.assertLessEqual(view.mapFromScene(view._item.boundingRect()).boundingRect().width(), view.viewport().width())
                view.zoom_to(4.0)
                view.resize(500, 300)
                QApplication.processEvents()
                self.assertEqual(view.transform().m11(), 4.0)
            finally:
                view.close()

    def test_status_label_sets_dynamic_properties(self) -> None:
        label = QLabel()

        set_status_label(label, "success", strong=True)

        self.assertEqual(label.property("role"), "status")
        self.assertEqual(label.property("state"), "success")
        self.assertEqual(label.property("emphasis"), "strong")

    def test_zoom_control_tracks_wheel_zoom_and_partner(self):
        from PyQt6.QtCore import QPoint, QPointF, Qt
        from PyQt6.QtGui import QWheelEvent
        from PyQt6.QtWidgets import QComboBox
        from src.ui.preview_controls import bind_zoom_control
        from src.ui.widgets import _SyncView

        first, second = _SyncView(), _SyncView()
        first.set_partner(second)
        second.set_partner(first)
        combo = QComboBox()
        combo.addItems(["Fit", "100%", "400%"])
        bind_zoom_control(combo, first, second)
        try:
            combo.activated.emit(2)
            self.assertEqual(combo.currentIndex(), 2)
            event = QWheelEvent(QPointF(40, 40), QPointF(40, 40), QPoint(), QPoint(0, 120),
                                Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
                                Qt.ScrollPhase.NoScrollPhase, False)
            second.wheelEvent(event)
            self.assertEqual(combo.currentIndex(), -1)
            self.assertEqual(combo.placeholderText(), "472%")
            self.assertAlmostEqual(first.transform().m11(), 4.72)
            self.assertAlmostEqual(second.transform().m11(), 4.72)
            combo.activated.emit(0)
            self.assertEqual(combo.currentIndex(), 0)
            self.assertTrue(first._fit_mode)
            self.assertTrue(second._fit_mode)
        finally:
            first.close()
            second.close()
            combo.close()

    def test_denoise_preview_preserves_fixed_zoom_before_and_after_render(self):
        import sqlite3
        from PyQt6.QtGui import QPixmap
        from src.ui.dialogs.denoise_preview_dialog import DenoisePreviewDialog

        with tempfile.TemporaryDirectory() as directory:
            frame = str(Path(directory) / "frame.png")
            pixmap = QPixmap(640, 360)
            pixmap.fill()
            pixmap.save(frame)
            conn = sqlite3.connect(":memory:")
            dialog = DenoisePreviewDialog(conn, "unused.mkv")
            try:
                dialog._zoom_combo.activated.emit(2)
                for _ in range(2):
                    dialog._on_frames_ready(frame, frame, "")
                    self.assertEqual(dialog._zoom_combo.currentIndex(), 2)
                    self.assertEqual(dialog._orig_view.transform().m11(), 4.0)
                    self.assertEqual(dialog._deno_view.transform().m11(), 4.0)
            finally:
                dialog.close()
                conn.close()

    def test_shared_previews_keep_zoom_when_first_frame_or_new_size_arrives(self):
        from PyQt6.QtGui import QPixmap
        from src.core.database import get_connection, init_db
        from src.ui.dialogs.process_dialog import ProcessDialog
        from src.ui.panels.preview_panel import PreviewPanel

        with tempfile.TemporaryDirectory() as directory:
            db = Path(directory) / "film.db"
            init_db(db)
            conn = get_connection(db)
            panel, dialog = PreviewPanel(), ProcessDialog(conn)
            try:
                for surface, ready in ((panel, lambda *paths: panel._on_render_done(panel._render_seq, *paths)),
                                       (dialog, dialog._on_preview_done)):
                    surface._zoom_combo.activated.emit(2)
                    for index, size in enumerate(((640, 360), (320, 180))):
                        frame = str(Path(directory) / f"{id(surface)}-{index}.png")
                        pixmap = QPixmap(*size)
                        pixmap.fill()
                        pixmap.save(frame)
                        ready(frame, frame, "")
                        self.assertEqual(surface._zoom_combo.currentIndex(), 2)
                        self.assertEqual(surface._orig_view.transform().m11(), 4.0)
                        self.assertEqual(surface._proc_view.transform().m11(), 4.0)
                    surface._zoom_combo.activated.emit(0)
                    ready(frame, frame, "")
                    self.assertEqual(surface._zoom_combo.currentIndex(), 0)
                    self.assertTrue(surface._orig_view._fit_mode)
            finally:
                panel.shutdown()
                panel.close()
                dialog.close()
                conn.close()

    def test_empty_state_follows_table_rows(self):
        from src.ui.panels.job_panel.panel import JobPanel
        panel = JobPanel()
        try:
            self.assertFalse(panel._empty_label.isHidden())
            panel._model.load([{"id": 1, "status": "pending"}])
            self.assertTrue(panel._empty_label.isHidden())
            panel._model.load([])
            self.assertFalse(panel._empty_label.isHidden())
        finally:
            panel.close()

    def test_section_can_collapse_from_keyboard_without_changing_activation(self):
        from PyQt6.QtCore import Qt
        from PyQt6.QtTest import QTest
        from src.ui.widgets import CollapsibleSection
        section = CollapsibleSection("Encoding", expanded=True, activatable=True)
        section.show()
        QTest.keyClick(section._collapse_btn, Qt.Key.Key_Space)
        self.assertFalse(section._expanded)
        self.assertFalse(section.is_active())
        self.assertTrue(section._body.isHidden())
        QTest.keyClick(section._collapse_btn, Qt.Key.Key_Space)
        self.assertTrue(section._expanded)
        section.close()

    def test_empty_playlist_cannot_be_accepted(self):
        from src.ui.dialogs.playlist_dialog import PlaylistDialog
        dialog = PlaylistDialog([])
        self.assertFalse(dialog._choose.isEnabled())
        dialog.accept()
        self.assertEqual(dialog.result(), 0)
        dialog.close()

    def test_theme_icon_assets_are_available(self):
        from src.ui.theme import APP_QSS
        from PyQt6.QtGui import QImage
        self.assertNotIn("@ASSETS@", APP_QSS)
        for name in ("arrow-up", "arrow-down", "arrow-right", "check"):
            self.assertFalse(QImage(str(ROOT / "src/ui/assets" / (name + ".png"))).isNull())

    def test_queue_pause_presentation_and_history_actions(self) -> None:
        from src.ui.panels.job_panel.panel import JobPanel
        from src.ui.panels.job_panel.model import row_actions

        panel = JobPanel()
        try:
            callback = mock.Mock()
            panel.set_bulk_callbacks(pause_toggled=callback)
            panel.set_paused(True)
            self.assertTrue(panel._pause_btn.isChecked())
            self.assertTrue(panel._model.is_paused)
            callback.assert_not_called()
            self.assertEqual([a[0] for a in row_actions("pending", paused=True)], ["delete"])
            self.assertEqual([a[0] for a in row_actions("error")], ["retry", "delete"])
            self.assertEqual(row_actions("cancelling"), [])
            panel._pause_btn.click()
            callback.assert_called_once_with(False)
        finally:
            panel.deleteLater()

    def test_queue_clear_delegates_to_cleanup_aware_controller(self) -> None:
        from src.ui.panels.job_panel.panel import JobPanel

        panel = JobPanel()
        try:
            clear = mock.Mock()
            panel.set_bulk_callbacks(clear_finished=clear)
            panel._clear_btn.click()
            clear.assert_called_once_with()
            panel.add_job({"id": 1, "status": "running", "progress": 0})
            panel.mark_deleting([1])
            panel.on_progress(1, 50)
            self.assertEqual(panel._model.status_at(0), "cancelling")
        finally:
            panel.deleteLater()

    def test_hint_label_sets_size_property(self) -> None:
        label = QLabel()

        set_hint_label(label, size="normal")

        self.assertEqual(label.property("role"), "hint")
        self.assertEqual(label.property("variant"), "normal")

    def test_field_label_sets_size_property(self) -> None:
        label = QLabel()

        set_field_label(label, size="large")

        self.assertEqual(label.property("role"), "fieldLabel")
        self.assertEqual(label.property("variant"), "large")

    def test_preset_param_status_bar_uses_theme_role(self) -> None:
        from src.ui.panels.preset_param_panel import PresetParamPanel

        panel = PresetParamPanel()
        try:
            label = panel._status_lbl

            self.assertEqual(label.objectName(), "paramStatusBar")
            self.assertEqual(label.property("role"), "status")
            self.assertEqual(label.property("state"), "error")
        finally:
            panel.deleteLater()

    def test_preset_browser_prioritizes_names_and_keeps_date_in_tooltip(self) -> None:
        from PyQt6.QtCore import Qt
        from src.ui.panels.preset_browser import PresetBrowser

        browser = PresetBrowser()
        try:
            browser._model.load([
                {
                    "id": 1,
                    "name": "清爽预览 - 降采样硬字幕",
                    "updated_at": "2026-09-04 13:24:01",
                }
            ])
            name_index = browser._model.index(0, 0)

            self.assertEqual(browser._model.columnCount(), 1)
            self.assertEqual(
                browser._model.data(name_index, Qt.ItemDataRole.ToolTipRole),
                "清爽预览 - 降采样硬字幕\n更新于 2026-09-04 13:24:01",
            )
            self.assertEqual(
                browser._table.textElideMode(),
                Qt.TextElideMode.ElideRight,
            )
        finally:
            browser.deleteLater()

    def test_media_list_keeps_paths_in_tooltips_without_horizontal_scroll(self) -> None:
        from PyQt6.QtCore import Qt
        from PyQt6.QtWidgets import QHeaderView
        from src.ui.panels.media_list import MediaList

        media_list = MediaList()
        try:
            media_list._model.load([
                {
                    "id": 1,
                    "title": "示例剧集 S01E01 第一集",
                    "path": r"E:\Shows\Sample Show\S01E01.mkv",
                    "container": "mkv",
                    "duration_sec": 3440.5,
                    "file_size_bytes": 8_400_000_000,
                }
            ])
            title_index = media_list._model.index(0, 0)

            self.assertTrue(media_list._table.isColumnHidden(4))
            self.assertEqual(
                media_list._table.horizontalScrollBarPolicy(),
                Qt.ScrollBarPolicy.ScrollBarAlwaysOff,
            )
            self.assertEqual(
                media_list._table.horizontalHeader().sectionResizeMode(0),
                QHeaderView.ResizeMode.Stretch,
            )
            self.assertEqual(media_list._table.columnWidth(1), 80)
            self.assertEqual(media_list._table.columnWidth(2), 72)
            self.assertEqual(media_list._table.columnWidth(3), 86)
            self.assertEqual(
                media_list._model.data(title_index, Qt.ItemDataRole.ToolTipRole),
                "示例剧集 S01E01 第一集\n"
                r"E:\Shows\Sample Show\S01E01.mkv",
            )
        finally:
            media_list.deleteLater()

    def test_add_files_submits_the_exact_selection_as_one_scan(self) -> None:
        from types import SimpleNamespace
        from src.ui.main_window import MainWindow

        paths = [r"D:\Shows\Episode01.mkv", r"E:\Movies\Feature.mp4"]
        window = SimpleNamespace(_run_scan=mock.Mock())

        with mock.patch(
            "src.ui.main_window.QFileDialog.getOpenFileNames",
            return_value=(paths, ""),
        ):
            MainWindow._on_add_files(window)

        window._run_scan.assert_called_once_with(paths)

    def test_denoise_preview_uses_shared_status_and_hint_roles(self) -> None:
        import sqlite3

        from src.ui.dialogs.denoise_preview_dialog import DenoisePreviewDialog
        from src.ui.widgets import _SyncView
        from PyQt6.QtWidgets import QPushButton

        conn = sqlite3.connect(":memory:")
        dialog = DenoisePreviewDialog(conn, "D:/Media/sample.mkv")
        try:
            self.assertEqual(dialog._status_label.objectName(), "denoisePreviewStatus")
            self.assertEqual(dialog._status_label.property("role"), "status")
            self.assertEqual(dialog._status_label.property("state"), "muted")
            self.assertEqual(dialog._hint_label.objectName(), "denoisePreviewHint")
            self.assertEqual(dialog._hint_label.property("role"), "hint")
            self.assertIsInstance(dialog._orig_view, _SyncView)
            self.assertIsInstance(dialog._deno_view, _SyncView)

            dialog._orig_view.scale(2.0, 2.0)
            dialog._deno_view.scale(2.0, 2.0)
            from PyQt6.QtWidgets import QComboBox
            zoom = next(
                control for control in dialog.findChildren(QComboBox)
                if control.accessibleName() == "画面缩放"
            )
            zoom.setCurrentIndex(1)
            zoom.activated.emit(1)
            self.assertEqual(dialog._orig_view.transform().m11(), 1.0)
            self.assertEqual(dialog._deno_view.transform().m11(), 1.0)

            dialog._on_error("test")
            self.assertEqual(dialog._status_label.property("state"), "error")
        finally:
            dialog.close()
            conn.close()

    def test_denoise_preview_cancels_worker_and_cleans_on_accept(self) -> None:
        import sqlite3

        from src.ui.dialogs.denoise_preview_dialog import DenoisePreviewDialog

        class FakeWorker:
            def __init__(self) -> None:
                self.running = True
                self.cancelled = False
                self.wait_timeout = None

            def isRunning(self) -> bool:
                return self.running

            def cancel(self) -> None:
                self.cancelled = True

            def wait(self, timeout: int) -> bool:
                self.wait_timeout = timeout
                self.running = False
                return True

        conn = sqlite3.connect(":memory:")
        dialog = DenoisePreviewDialog(conn, "D:/Media/sample.mkv")
        worker = FakeWorker()
        dialog._worker = worker
        preview_dir = Path(dialog._tmp_dir)

        dialog.accept()

        self.assertTrue(worker.cancelled)
        self.assertEqual(worker.wait_timeout, 5000)
        self.assertFalse(preview_dir.exists())
        conn.close()

    def test_process_dialog_preview_is_themed_and_fits_720p_height(self) -> None:
        from src.core.database import get_connection, init_db
        from src.ui.dialogs.process_dialog import ProcessDialog
        from PyQt6.QtWidgets import QLabel, QScrollArea

        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "film.db"
            init_db(db_path)
            conn = get_connection(db_path)
            dialog = ProcessDialog(conn)
            try:
                self.assertLessEqual(dialog.minimumHeight(), 640)
                self.assertEqual(dialog._time_edit.accessibleName(), "预览时间点")
                self.assertLessEqual(dialog._time_edit.width(), 108)
                self.assertEqual(dialog._refresh_btn.property("role"), "primary")
                self.assertEqual(dialog._diff_btn.accessibleName(), "差异图")
                self.assertEqual(dialog._zoom_combo.count(), 3)
                self.assertEqual(
                    dialog._orig_view.parentWidget().objectName(),
                    "previewFramePane",
                )
                self.assertIsNotNone(dialog.findChild(object, "previewControlBar"))
                self.assertIsNotNone(
                    dialog.findChild(QScrollArea, "processParamScroll")
                )
                self.assertEqual(dialog._denoise_stack.objectName(), "denoiseParamStack")
                in_place_title = dialog.findChild(QLabel, "inPlaceOutputTitle")
                self.assertIsNotNone(in_place_title)
                self.assertEqual(in_place_title.property("role"), "inPlaceTitle")
            finally:
                dialog.close()
                conn.close()

    def test_process_dialog_cooperatively_cancels_preview_on_close(self) -> None:
        from src.core.database import get_connection, init_db
        from src.ui.dialogs.process_dialog import ProcessDialog

        class FakeWorker:
            def __init__(self) -> None:
                self.cancelled = False
                self.wait_timeout = None
                self.running = True

            def isRunning(self) -> bool:
                return self.running

            def cancel(self) -> None:
                self.cancelled = True

            def wait(self, timeout: int) -> bool:
                self.wait_timeout = timeout
                self.running = False
                return True

        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "film.db"
            init_db(db_path)
            conn = get_connection(db_path)
            dialog = ProcessDialog(conn)
            worker = FakeWorker()
            dialog._worker = worker
            preview_dir = Path(dialog._tmp_dir)

            dialog.close()

            self.assertTrue(worker.cancelled)
            self.assertEqual(worker.wait_timeout, 5000)
            self.assertFalse(preview_dir.exists())
            conn.close()

    def test_process_dialog_accept_cleans_preview_resources(self) -> None:
        from src.core.database import get_connection, init_db
        from src.ui.dialogs.process_dialog import ProcessDialog

        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "film.db"
            init_db(db_path)
            conn = get_connection(db_path)
            dialog = ProcessDialog(conn)
            preview_dir = Path(dialog._tmp_dir)

            dialog.accept()

            self.assertFalse(preview_dir.exists())
            conn.close()

    def test_process_dialog_keeps_resources_when_preview_will_not_stop(self) -> None:
        from src.core.database import get_connection, init_db
        from src.ui.dialogs.process_dialog import ProcessDialog

        class StuckWorker:
            def isRunning(self) -> bool:
                return True

            def cancel(self) -> None:
                pass

            def wait(self, timeout: int) -> bool:
                return False

        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "film.db"
            init_db(db_path)
            conn = get_connection(db_path)
            dialog = ProcessDialog(conn)
            dialog._worker = StuckWorker()
            preview_dir = Path(dialog._tmp_dir)

            self.assertFalse(dialog.close())
            self.assertTrue(preview_dir.exists())
            self.assertEqual(dialog._preview_status.text(), "正在取消…")

            dialog._worker = None
            dialog.close()
            conn.close()

    def test_preset_param_panel_disposes_embedded_editor_resources(self) -> None:
        from src.core.database import get_connection, init_db
        from src.ui.panels.preset_param_panel import PresetParamPanel

        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "film.db"
            init_db(db_path)
            conn = get_connection(db_path)
            panel = PresetParamPanel()
            panel.set_connection(conn)
            panel.load_preset(None, new=True)
            preview_dir = Path(panel._editor._tmp_dir)
            cleared = mock.Mock()
            panel.configuration_changed.connect(cleared)

            panel.load_preset(None)

            cleared.assert_called_once_with()
            with self.assertRaises(ValueError):
                panel.current_configuration()
            self.assertFalse(preview_dir.exists())
            panel.deleteLater()
            conn.close()

    def test_language_alias_choice_stays_available_without_rewriting_preset(self):
        from PyQt6.QtWidgets import QComboBox
        from src.ui.process_editor import ProcessEditorMixin
        from src.ui.process_param_applier import _restore_language_choice
        combo = QComboBox()
        ui = mock.Mock(_LANG_DISPLAY_NAMES=ProcessEditorMixin._LANG_DISPLAY_NAMES)
        ProcessEditorMixin._fill_lang_combo(ui, combo, ["zh", "en"], audio=True)
        _restore_language_choice(combo, "chi")
        self.assertEqual(combo.currentData(), "chi")
        self.assertNotIn("无此轨", combo.currentText())
        ProcessEditorMixin._fill_lang_combo(ui, combo, ["en"], audio=True)
        self.assertEqual(combo.currentData(), "chi")
        self.assertIn("无此轨", combo.currentText())
        ProcessEditorMixin._fill_lang_combo(ui, combo, ["zho"], audio=True)
        self.assertNotIn("无此轨", combo.currentText())
        _restore_language_choice(combo, "jpn")
        self.assertIn("无此轨", combo.currentText())
        combo.close()

    def test_short_denoise_pages_do_not_stretch_algorithm_row(self):
        from PyQt6.QtTest import QTest
        from src.core.database import get_connection, init_db
        from src.ui.process_editor import ProcessEditor
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "film.db"
            init_db(path)
            conn = get_connection(path)
            editor = ProcessEditor(conn)
            try:
                editor.resize(560, 760)
                editor.show()
                for algorithm in ("vbm3d", "hqdn3d", "bm3d_final", "nlmeans_opencl"):
                    editor._denoise_combo.setCurrentIndex(editor._denoise_combo.findData(algorithm))
                    editor._params_widget.ensureWidgetVisible(editor._sec_denoise)
                    QTest.qWait(30)
                    row = editor._denoise_combo.parentWidget()
                    self.assertEqual(row.height(), editor._ROW_H)
                    self.assertLessEqual(row.y(), 12)
                    gap = editor._denoise_stack.y() - row.geometry().bottom()
                    self.assertLessEqual(gap, 10)
                    self.assertLessEqual(editor._sec_denoise.height(), editor._sec_denoise.sizeHint().height())
            finally:
                editor.close()
                conn.close()

    def test_preset_param_panel_keeps_editor_when_shutdown_times_out(self) -> None:
        from src.ui.panels.preset_param_panel import PresetParamPanel

        editor = mock.Mock()
        editor._prepare_to_close.return_value = False
        panel = PresetParamPanel()
        panel._editor = editor

        self.assertFalse(panel.shutdown(timeout_ms=42))

        editor._prepare_to_close.assert_called_once_with(42)
        editor.deleteLater.assert_not_called()
        self.assertIs(panel._editor, editor)
        panel._editor = None
        panel.deleteLater()

    def test_preview_panel_ignores_stale_render_errors(self) -> None:
        from src.ui.panels.preview_panel import PreviewPanel

        panel = PreviewPanel()
        panel._render_seq = 7
        panel._status_lbl.setText("当前目标")

        with mock.patch(
            "src.ui.panels.preview_panel.QMessageBox.critical"
        ) as critical:
            panel._on_render_error(6, "旧目标失败")

        self.assertEqual(panel._status_lbl.text(), "当前目标")
        critical.assert_not_called()
        panel.shutdown()
        panel.deleteLater()

    def test_preview_panel_clear_cancels_active_render(self) -> None:
        from src.ui.panels.preview_panel import PreviewPanel

        worker = mock.Mock()
        worker.isRunning.return_value = True
        panel = PreviewPanel()
        panel._worker = worker
        render_seq = panel._render_seq

        panel.clear()

        worker.cancel.assert_called_once()
        self.assertEqual(panel._render_seq, render_seq + 1)
        self.assertTrue(panel.is_rendering())
        worker.isRunning.return_value = False
        panel.shutdown()
        panel.deleteLater()

    def test_preview_panel_shutdown_waits_before_cleanup(self) -> None:
        from src.ui.panels.preview_panel import PreviewPanel

        worker = mock.Mock()
        worker.isRunning.return_value = True
        worker.wait.return_value = True
        panel = PreviewPanel()
        panel._worker = worker
        preview_dir = Path(panel._tmp_dir)

        self.assertTrue(panel.shutdown(timeout_ms=456))

        worker.cancel.assert_called_once()
        worker.wait.assert_called_once_with(456)
        self.assertFalse(preview_dir.exists())
        panel.deleteLater()

    def test_main_window_waits_for_background_work_before_closing_db(self) -> None:
        from PyQt6.QtTest import QTest
        from PyQt6.QtWidgets import QMainWindow

        from src.ui.main_window import MainWindow

        window = MainWindow.__new__(MainWindow)
        QMainWindow.__init__(window)
        worker = mock.Mock()
        worker.isRunning.return_value = True
        del worker.cancel
        window._scan_worker = worker
        window._detect_worker = None
        window._match_worker = None
        window._preview_panel = mock.Mock()
        window._preview_panel.is_rendering.return_value = True
        window._preview_panel.shutdown.return_value = True
        window._preset_param_panel = mock.Mock()
        window._preset_param_panel.is_busy.return_value = True
        window._preset_param_panel.shutdown.return_value = True
        window._job_queue = mock.Mock()
        window._job_queue.is_idle.return_value = False
        window._job_queue.shutdown.return_value = True
        window._status_bar = mock.Mock()
        window._conn = mock.Mock()
        window._shutdown_started = False
        window._shutdown_complete = False
        window._shutdown_drain_pending = False
        window.show()

        try:
            self.assertFalse(window.close())
            self.assertFalse(window.isEnabled())
            worker.requestInterruption.assert_called_once()
            window._preview_panel.cancel_render.assert_called_once()
            window._preset_param_panel.cancel_editor_preview.assert_called_once()
            window._job_queue.begin_shutdown.assert_called_once()
            window._conn.close.assert_not_called()

            worker.isRunning.return_value = False
            window._preview_panel.is_rendering.return_value = False
            window._preset_param_panel.is_busy.return_value = False
            window._job_queue.is_idle.return_value = True
            QTest.qWait(250)

            self.assertTrue(window._shutdown_complete)
            window._preview_panel.shutdown.assert_called_once_with(0)
            window._preset_param_panel.shutdown.assert_called_once_with(0)
            window._job_queue.shutdown.assert_called_once_with(0)
            window._conn.close.assert_called_once()
            self.assertFalse(window.isVisible())
        finally:
            if window.isVisible():
                window._shutdown_complete = True
                window.close()
            window.deleteLater()

    def test_collapsible_section_exposes_theme_states(self) -> None:
        from src.ui.widgets import CollapsibleSection

        section = CollapsibleSection("降噪", activatable=True)
        try:
            self.assertEqual(section._header.objectName(), "collapsibleHeader")
            self.assertEqual(section._header.property("active"), False)
            self.assertEqual(section._title_lbl.property("role"), "sectionTitle")
            self.assertEqual(section._title_lbl.property("state"), "inactive")
            self.assertEqual(section._check.property("role"), "sectionToggle")
            self.assertEqual(section._body.objectName(), "collapsibleBody")

            section._check.setChecked(True)

            self.assertEqual(section._header.property("active"), True)
            self.assertEqual(section._title_lbl.property("state"), "active")
        finally:
            section.deleteLater()

    def test_library_tree_uses_global_theme_hook(self) -> None:
        from src.ui.panels.library_panel import LibraryPanel

        panel = LibraryPanel()
        try:
            self.assertEqual(panel._tree.objectName(), "libraryTree")
            self.assertEqual(panel._tree.styleSheet(), "")
        finally:
            panel.deleteLater()

    def test_process_param_applier_restores_saved_controls(self) -> None:
        from PyQt6.QtCore import Qt

        from src.core.database import get_connection, init_db
        from src.ui.dialogs.process_dialog import ProcessDialog

        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "film.db"
            init_db(db_path)
            conn = get_connection(db_path)
            dialog = ProcessDialog(conn)
            try:
                params = {
                    "bdmv_dir": "D:/Disc",
                    "codec": "libx265",
                    "cq": 22,
                    "algo": "vbm3d",
                    "params": {
                        "sigma": 7.5,
                        "sigma_uv": 4.0,
                        "block_size": 8,
                        "device_id": 1,
                    },
                    "resolution": "-2:720",
                    "use_gpu_scale": False,
                    "mode": "hard",
                    "tracks": [
                        {"path": "D:/Subs/sample.chs.ass", "language": "chi"}
                    ],
                    "subtitle_default_lang": "chi",
                    "subtitle_folder": "D:/Subs",
                    "default_audio_lang": "jpn",
                    "default_subtitle_lang": "none",
                }

                dialog._apply_params(params)

                self.assertTrue(dialog._sec_bluray.is_active())
                self.assertTrue(dialog._sec_encoder.is_active())
                self.assertTrue(dialog._sec_denoise.is_active())
                self.assertTrue(dialog._sec_downsample.is_active())
                self.assertTrue(dialog._sec_subtitle.is_active())
                self.assertTrue(dialog._sec_default_tracks.is_active())
                self.assertEqual(dialog._bdmv_dir_edit.text(), "D:/Disc")
                self.assertEqual(dialog._codec_combo.currentData(), "libx265")
                self.assertEqual(dialog._cq_spin.value(), 22)
                self.assertEqual(dialog._denoise_combo.currentData(), "vbm3d")
                self.assertEqual(dialog._dn_vbm3d_sigma.value(), 8)
                self.assertEqual(dialog._dn_bm3d_ffmpeg_sigma.value(), 8)
                self.assertTrue(dialog._ds_w_auto.isChecked())
                self.assertEqual(dialog._ds_h.value(), 720)
                self.assertFalse(dialog._ds_use_gpu_scale.isChecked())
                self.assertEqual(dialog._sub_list.count(), 1)
                self.assertEqual(
                    dialog._sub_list.item(0).data(Qt.ItemDataRole.UserRole),
                    "D:/Subs/sample.chs.ass",
                )
                self.assertEqual(dialog._default_audio_combo.currentData(), "jpn")
                self.assertEqual(dialog._default_sub_combo.currentData(), "none")
            finally:
                dialog.close()
                conn.close()


if __name__ == "__main__":
    unittest.main()
