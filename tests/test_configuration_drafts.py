from __future__ import annotations

import json
import copy
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


class ConfigurationSnapshotTests(unittest.TestCase):
    def test_nested_parameters_are_detached_at_capture_and_read(self):
        from src.core.process_configuration import ProcessConfiguration

        params = {"tracks": [{"path": "first.ass"}]}
        snapshot = ProcessConfiguration.capture("subtitle", params)
        params["tracks"][0]["path"] = "second.ass"
        first_read = snapshot.parameters()
        first_read["tracks"].clear()
        self.assertEqual(snapshot.parameters(), {"tracks": [{"path": "first.ass"}]})


class ConfigurationDraftTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            from PyQt6.QtWidgets import QApplication
        except ModuleNotFoundError:
            raise unittest.SkipTest("PyQt6 is not installed")
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        from src.core.database import get_connection, init_db, save_preset
        from src.ui.main_window import MainWindow

        self.tmp = tempfile.TemporaryDirectory(prefix="film_draft_unit_")
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "film.db"
        init_db(self.path)
        self.conn = get_connection(self.path)
        self.addCleanup(self.conn.close)
        save_preset(self.conn, "First", "transcode", '{"codec":"libx265","cq":24}')
        save_preset(self.conn, "Second", "transcode", '{"codec":"libx265","cq":28}')
        for mid in (1, 2):
            self.conn.execute(
                "INSERT INTO media_files(id,path,title) VALUES (?,?,?)",
                (mid, str(Path(self.tmp.name) / f"source{mid}.mkv"), f"Movie {mid}"),
            )
        self.conn.commit()
        self.ids = [row[0] for row in self.conn.execute("SELECT id FROM presets ORDER BY id")]
        with mock.patch("src.ui.main_window.init_db"), \
             mock.patch("src.ui.main_window.get_connection", return_value=self.conn), \
             mock.patch.object(MainWindow, "_start_tool_detection"):
            self.window = MainWindow()
        self.addCleanup(self._close_window)
        self.panel = self.window._preset_param_panel
        self.window._on_media_multi_selected([1])
        self.window._preset_browser.set_current_preset(self.ids[0])
        from src.services.preflight import PreflightItem
        review = mock.patch.object(self.window._dispatcher, "review_batch", side_effect=lambda ids, op, params: [
            PreflightItem(mid, "sample", op, copy.deepcopy(params)) for mid in ids])
        self.review = review.start()
        self.addCleanup(review.stop)

    def _close_window(self):
        with mock.patch.object(self.panel, "confirm_discard", return_value=True):
            self.window.close()
            for _ in range(20):
                self.app.processEvents()
        self.assertTrue(self.window._shutdown_complete)
        self.window.deleteLater()

    def _edit(self):
        self.panel._editor._cq_spin.setValue(19)

    def test_each_edit_collects_once_and_snapshot_reads_are_detached(self):
        editor = self.panel._editor
        with mock.patch.object(editor, "_collect_params", wraps=editor._collect_params) as collect:
            self._edit()
            first = self.panel.current_configuration()
            self.panel.current_configuration()
            self.panel.is_dirty()
            self.assertEqual(collect.call_count, 1)
        value = first.parameters()
        value["cq"] = 40
        self.assertEqual(self.panel.current_configuration().parameters()["cq"], 19)
        editor._cq_spin.setValue(20)
        self.assertEqual(first.parameters()["cq"], 19)
        self.assertEqual(self.panel.current_configuration().parameters()["cq"], 20)

    def test_non_widget_parameters_invalidate_snapshot(self):
        editor = self.panel._editor
        values = {"codec": "libx265", "cq": 24, "tracks": [{"path": "first.srt"}]}
        editor._apply_params(values)
        self.panel.current_configuration()
        values["tracks"][0]["timing"] = {"offset_ms": 25}
        editor._apply_params(values)
        self.assertEqual(self.panel.current_configuration().parameters()["tracks"][0]["timing"], {"offset_ms": 25})

    def test_progress_only_skips_summary_and_detail_work(self):
        queue = self.window._job_panel
        queue._model.load([{"id": 1, "status": "running", "progress": 1, "file_path": "missing.mkv"}])
        changed = []
        queue._model.dataChanged.connect(lambda first, last, *_: changed.append((first.column(), last.column())))
        with mock.patch.object(queue, "_update_summary") as summary, mock.patch.object(queue, "_update_details") as details:
            queue.on_progress(1, 2)
            summary.assert_not_called()
            details.assert_not_called()
            self.assertEqual(changed, [(2, 2)])
            queue._model.update_row(1, status="done")
            summary.assert_called_once()

    def test_preview_preserves_rename_marks_picture_changes_and_clears_new_source(self):
        from PyQt6.QtGui import QImage
        preview = self.window._preview_panel
        params = self.panel.current_configuration().parameters()
        preview.set_target(1, "transcode", params, "First")
        path = Path(self.tmp.name) / "frame.png"
        frame = QImage(160, 90, QImage.Format.Format_RGB32)
        frame.fill(0x336677)
        self.assertTrue(frame.save(str(path)))
        preview._on_render_done(preview._render_seq, str(path), str(path), "")
        seq = preview._render_seq
        preview.set_target(1, "transcode", {**params, "output_stem": "renamed"}, "New name")
        self.assertEqual(preview._render_seq, seq)
        self.assertFalse(preview._stale)
        self.assertIsNotNone(preview._proc_view._item)
        preview.set_target(1, "transcode", {**params, "cq": 10}, "Changed")
        self.assertTrue(preview._stale)
        self.assertEqual(preview._status_lbl.text(), "待更新")
        self.assertFalse(preview._diff_btn.isEnabled())
        self.assertIsNotNone(preview._proc_view._item)
        preview._on_render_done(seq, str(path), str(path), "")
        self.assertTrue(preview._stale)
        preview.set_target(2, "transcode", params, "Second source")
        self.assertFalse(preview._stale)
        self.assertFalse(preview._last_proc)

    def test_editor_is_owned_widget_not_hidden_dialog(self):
        from PyQt6.QtWidgets import QDialog
        from src.ui.process_editor import ProcessEditor

        editor = self.panel._editor
        self.assertIsInstance(editor, ProcessEditor)
        self.assertNotIsInstance(editor, QDialog)
        self.assertIs(editor.parentWidget(), self.panel._editor_slot)
        self.assertIs(editor._params_widget.parentWidget(), editor)
        self.assertFalse(editor.isWindow())

    def test_bad_presets_keep_existing_draft_and_editor(self):
        from src.core.database import save_preset
        self._edit()
        editor = self.panel._editor
        before = self.panel._draft_state()
        for params in ('[]', '{broken', '{"config_version":99}', '{"codec":"libx265","output_stem":null}',
                       '{"codec":"libx265","algo":"hqdn3d","params":{"ls":[]}}',
                       '{"only_downscale":"false"}'):
            with self.subTest(params=params):
                save_preset(self.conn, "Broken", "transcode", params)
                pid = self.conn.execute("SELECT id FROM presets WHERE name='Broken'").fetchone()[0]
                with mock.patch.object(self.panel, "confirm_discard", return_value=True):
                    self.assertFalse(self.panel.load_preset(pid))
                self.assertIs(self.panel._editor, editor)
                self.assertEqual(self.panel._draft_state(), before)

    def test_parameter_tabs_never_change_draft(self):
        editor = self.panel._editor
        before = self.panel._draft_state()
        for index in range(3):
            editor._params_widget.tabs.setCurrentIndex(index)
        editor._params_widget.ensureWidgetVisible(editor._sec_subtitle)
        self.assertEqual(editor._params_widget.tabs.currentIndex(), 1)
        self.assertEqual(self.panel._draft_state(), before)
        self.assertFalse(self.panel.is_dirty())

    def test_subtitle_timing_roundtrip_invalid_draft_and_reset(self):
        editor = self.panel._editor
        values = {"mode": "soft", "tracks": [{"path": "test.srt"}],
                  "subtitle_timing": {"offset_ms": -750, "fps_in": "24000/1001", "fps_out": "25"}}
        editor._apply_params(values)
        self.assertEqual(editor._collect_params()["subtitle_timing"], values["subtitle_timing"])
        self.assertTrue(self.panel.is_dirty())
        self.assertEqual(self.panel.current_configuration().parameters()["subtitle_timing"], values["subtitle_timing"])
        editor._sub_fps_out.clear()
        self.assertFalse(self.window._process_btn.isEnabled())
        self.assertEqual(self.window._preview_panel._operation, "")
        self.assertTrue(editor._sub_timing_status.text())
        editor._sub_fps_out.setText("25")
        self.assertTrue(self.window._process_btn.isEnabled())
        self.assertTrue(self.panel._on_save())
        saved = json.loads(self.conn.execute("SELECT params FROM presets WHERE id=?", (self.ids[0],)).fetchone()[0])
        self.assertEqual(saved["subtitle_timing"], values["subtitle_timing"])
        editor._apply_params({"tracks": [{"path": "old.srt"}]})
        self.assertEqual(editor._sub_offset.value(), 0)
        self.assertFalse(editor._sub_fps_in.text())
        self.assertNotIn("subtitle_timing", editor._collect_params())

    def test_template_and_track_rules_are_saved_without_private_job_state(self):
        self.assertTrue(self.panel.load_template("mobile"))
        config = self.panel.current_configuration()
        self.assertEqual(config.operation, "downsample")
        self.assertEqual(config.parameters()["hdr_mode"], "sdr")
        self.assertEqual(config.parameters()["audio_mode"], "aac_stereo")
        self.assertTrue(config.parameters()["only_downscale"])
        self.assertTrue(self.panel.is_dirty())
        self.assertIsNone(self.window._preset_browser._selected_preset())
        rules = [{"stream_index": 1, "is_default": True}]
        self.panel._editor.set_track_rules(rules)
        rules[0]["is_default"] = False
        self.assertTrue(self.panel.current_configuration().parameters()["track_rules"][0]["is_default"])
        self.assertTrue(self.panel._on_save())
        saved = self.conn.execute("SELECT params FROM presets WHERE id=?", (self.panel.current_preset_id(),)).fetchone()[0]
        self.assertNotIn("_job_output", saved)
        self.assertFalse(self.panel.is_dirty())

    def test_cancel_template_keeps_current_draft(self):
        from PyQt6.QtWidgets import QMessageBox
        self._edit()
        editor = self.panel._editor
        with mock.patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Cancel):
            self.assertFalse(self.panel.load_template("archive"))
        self.assertIs(self.panel._editor, editor)
        self.assertEqual(self.panel.current_configuration().parameters()["cq"], 19)

    def test_switching_preset_releases_whole_editor(self):
        from PyQt6.QtCore import QCoreApplication, QEvent
        from PyQt6 import sip

        old = self.panel._editor
        old_form = old._params_widget
        directory = Path(old._tmp_dir)
        self.panel.load_preset(self.ids[1])
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.assertTrue(sip.isdeleted(old))
        self.assertTrue(sip.isdeleted(old_form))
        self.assertFalse(directory.exists())

    def test_draft_updates_preview_and_submission_without_saving(self):
        self._edit()
        self.assertTrue(self.panel.is_dirty())
        self.assertEqual(self.window._preview_panel._params["cq"], 19)
        with mock.patch.object(self.window._dispatcher, "dispatch") as dispatch:
            self.window._on_process()
        self.assertEqual(dispatch.call_args.args[2]["cq"], 19)
        saved = self.conn.execute("SELECT params FROM presets WHERE id=?", (self.ids[0],)).fetchone()[0]
        self.assertEqual(json.loads(saved)["cq"], 24)

    def test_each_batch_submission_gets_an_independent_snapshot(self):
        self._edit()
        self.window._on_media_multi_selected([1, 2])
        submitted = []

        def dispatch(mid, op, params):
            submitted.append((mid, op, params["cq"]))
            params["cq"] = 0
            self.panel._editor._cq_spin.setValue(30)

        with mock.patch.object(self.window._dispatcher, "dispatch", side_effect=dispatch):
            self.window._on_process()
        self.assertEqual(submitted, [(1, "transcode", 19), (2, "transcode", 19)])

    def test_cancelled_preflight_does_not_submit_a_job(self):
        self.review.side_effect = None
        self.review.return_value = []
        with mock.patch.object(self.window._dispatcher, "dispatch") as dispatch:
            self.window._on_process()
        dispatch.assert_not_called()

    def test_short_clip_uses_the_same_reviewed_snapshot_path(self):
        with mock.patch.object(self.window._dispatcher, "dispatch") as dispatch:
            self.window._on_export_clip(1, 2)
        params = dispatch.call_args.args[2]
        self.assertEqual((params["preview_start"], params["preview_duration"]), (1, 2))
        self.assertIn("_batch_id", params)

    def test_media_switch_keeps_editor_and_updates_output_preview(self):
        self._edit()
        editor = self.panel._editor
        # Preserve the existing title-first naming policy; test the fallback.
        self.conn.execute("UPDATE media_files SET title='' WHERE id=2")
        self.conn.commit()
        editor._out_stem_edit.setText("draft-name")
        self.window._on_media_multi_selected([2])
        self.assertIs(self.panel._editor, editor)
        self.assertEqual(self.window._preview_panel._media_id, 2)
        self.assertEqual(editor._cq_spin.value(), 19)
        self.assertIn("draft-name", self.window._output_file_label.text())

    def test_clearing_actual_table_selection_disables_the_single_submit_action(self):
        from PyQt6.QtWidgets import QPushButton
        self.window._media_list._table.selectRow(0)
        self.window._media_list._table.clearSelection()
        self.assertIsNone(self.window._current_media_id)
        self.assertFalse(self.window._process_btn.isEnabled())
        self.assertFalse(self.window._process_action.isEnabled())
        self.assertEqual(len([b for b in self.window.findChildren(QPushButton) if b.text() == "检查并入队"]), 1)
        with mock.patch.object(self.window._dispatcher, "dispatch") as dispatch:
            self.window._on_process()
        dispatch.assert_not_called()

    def test_library_refresh_retains_directory_and_returns_to_all_when_removed(self):
        folder = str(Path(self.tmp.name) / "Subfolder")
        self.conn.execute("UPDATE media_files SET path=? WHERE id=2", (str(Path(folder) / "two.mkv"),))
        self.conn.commit()
        self.window._refresh_all()
        self.window._on_library_directory_selected(folder)
        self.window._media_list._table.selectRow(0)
        self.window._refresh_all()
        self.assertEqual(self.window._current_library_dir, folder)
        self.assertEqual([r["id"] for r in self.window._media_list._model._rows], [2])
        self.assertEqual(self.window._selected_media_ids, [2])
        self.conn.execute("DELETE FROM media_files WHERE id=2")
        self.conn.commit()
        self.window._refresh_all()
        self.assertIsNone(self.window._current_library_dir)
        self.assertEqual([r["id"] for r in self.window._media_list._model._rows], [1])
        self.assertFalse(self.window._process_btn.isEnabled())

    def test_disc_source_can_submit_without_unrelated_media_selection(self):
        self.panel.load_preset(None, new=True)
        self.panel._editor._apply_params({"bdmv_dir": self.tmp.name})
        self.window._on_media_multi_selected([])
        self.assertEqual(self.panel.current_configuration().operation, "remux_bluray")
        self.assertTrue(self.window._process_btn.isEnabled())
        with mock.patch.object(self.window._dispatcher, "dispatch_batch") as dispatch:
            self.window._on_process()
        self.assertEqual(dispatch.call_args.args[:2], ([], "remux_bluray"))

    def test_cancel_switch_restores_selection_and_keeps_draft(self):
        from PyQt6.QtWidgets import QMessageBox

        self._edit()
        editor = self.panel._editor
        with mock.patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Cancel):
            self.window._preset_browser.set_current_preset(self.ids[1])
        self.assertIs(self.panel._editor, editor)
        self.assertEqual(self.window._preset_browser.current_preset_id(), self.ids[0])
        self.assertTrue(self.panel.is_dirty())

    def test_discard_switch_loads_requested_preset(self):
        from PyQt6.QtWidgets import QMessageBox

        self._edit()
        with mock.patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Discard):
            self.window._preset_browser.set_current_preset(self.ids[1])
        self.assertEqual(self.panel._editor._cq_spin.value(), 28)
        self.assertFalse(self.panel.is_dirty())

    def test_save_then_switch_keeps_requested_browser_selection(self):
        from PyQt6.QtWidgets import QMessageBox

        self._edit()
        with mock.patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Save):
            self.window._preset_browser.set_current_preset(self.ids[1])
        self.assertEqual(self.window._preset_browser.current_preset_id(), self.ids[1])
        self.assertEqual(self.panel.current_preset_id(), self.ids[1])
        saved = self.conn.execute("SELECT params FROM presets WHERE id=?", (self.ids[0],)).fetchone()[0]
        self.assertEqual(json.loads(saved)["cq"], 19)

    def test_save_failure_keeps_draft_and_blocks_switch(self):
        from PyQt6.QtWidgets import QMessageBox

        self._edit()
        self.panel._name_edit.clear()
        with mock.patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Save):
            self.assertFalse(self.panel.load_preset(self.ids[1]))
        self.assertTrue(self.panel.is_dirty())
        self.assertEqual(self.panel.current_preset_id(), self.ids[0])

    def test_save_does_not_rebuild_editor_or_start_jobs(self):
        self._edit()
        editor = self.panel._editor
        with mock.patch.object(self.window._dispatcher, "dispatch") as dispatch:
            self.assertTrue(self.panel._on_save())
        dispatch.assert_not_called()
        self.assertIs(self.panel._editor, editor)
        self.assertFalse(self.panel.is_dirty())

    def test_new_unnamed_configuration_can_be_submitted(self):
        self.window._on_preset_manage_request(None, "new")
        self.panel._editor._sec_encoder._check.setChecked(True)
        with mock.patch.object(self.window._dispatcher, "dispatch") as dispatch:
            self.window._process_btn.click()
        dispatch.assert_called_once()
        self.assertIsNone(self.panel.current_preset_id())
        self.assertIsNone(self.window._preset_browser._selected_preset())

    def test_invalid_configuration_clears_old_preview_and_disables_submission(self):
        self.panel._editor._sec_bluray._check.setChecked(True)
        self.assertFalse(self.window._process_btn.isEnabled())
        self.assertEqual(self.window._preview_panel._operation, "")

    def test_cleared_configuration_clears_preview_and_disables_submission(self):
        self.assertTrue(self.window._process_btn.isEnabled())
        self.panel.load_preset(None)
        self.assertIsNone(self.panel._editor)
        self.assertFalse(self.window._process_btn.isEnabled())
        self.assertFalse(self.window._process_action.isEnabled())
        self.assertEqual(self.window._preview_panel._operation, "")

    def test_missing_preset_does_not_mark_existing_draft_saved(self):
        from PyQt6.QtWidgets import QMessageBox

        self._edit()
        with mock.patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Discard):
            self.assertFalse(self.panel.load_preset(9999))
        self.assertTrue(self.panel.is_dirty())

    def test_language_selection_survives_unmatched_media(self):
        editor = self.panel._editor
        editor._default_audio_combo.addItem("Japanese", "jpn")
        editor._default_audio_combo.setCurrentIndex(editor._default_audio_combo.findData("jpn"))
        self.window._on_media_multi_selected([2])
        self.assertEqual(editor._default_audio_combo.currentData(), "jpn")

    def test_close_can_be_cancelled_before_shutdown(self):
        from PyQt6.QtGui import QCloseEvent
        from PyQt6.QtWidgets import QMessageBox

        self._edit()
        event = QCloseEvent()
        with mock.patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Cancel):
            self.window.closeEvent(event)
        self.assertFalse(event.isAccepted())
        self.assertFalse(self.window._shutdown_started)
        self.assertTrue(self.panel.is_dirty())

    def test_media_context_and_hdr_banner_follow_selection_without_changing_draft(self):
        self.conn.execute(
            "INSERT INTO media_streams(media_id,stream_index,stream_type,hdr_format) "
            "VALUES (2,0,'video','HDR10')")
        self.conn.commit()
        self._edit()
        editor = self.panel._editor
        snapshot = self.panel.current_configuration()
        self.window._on_media_multi_selected([2])
        self.assertEqual(editor._media_row["id"], 2)
        self.assertEqual(editor._hdr_format, "HDR10")
        self.assertFalse(editor._hdr_label.isHidden())
        self.assertEqual(self.panel.current_configuration(), snapshot)
        self.window._on_media_multi_selected([])
        self.assertIsNone(editor._media_row)
        self.assertTrue(editor._hdr_label.isHidden())

    def test_new_configuration_can_be_cancelled(self):
        from PyQt6.QtWidgets import QMessageBox

        self._edit()
        with mock.patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Cancel):
            self.window._on_preset_manage_request(None, "new")
        self.assertEqual(self.panel.current_preset_id(), self.ids[0])
        self.assertEqual(self.panel._editor._cq_spin.value(), 19)

    def test_preset_and_template_selection_keeps_the_workspace_view(self):
        self.assertEqual(self.window._workspace.currentIndex(), 0)
        self.window._preset_browser.set_current_preset(self.ids[1])
        self.assertEqual(self.window._workspace.currentIndex(), 0)
        self.window._view_tabs.setCurrentIndex(1)
        self.window._preset_browser.set_current_preset(self.ids[0])
        self.assertEqual(self.window._workspace.currentIndex(), 1)
        self.panel.load_template("archive")
        self.assertEqual(self.window._workspace.currentIndex(), 1)

    def test_delete_preset_can_be_cancelled_by_unsaved_guard(self):
        from PyQt6.QtWidgets import QMessageBox

        self._edit()
        with mock.patch.object(QMessageBox, "question", side_effect=[
            QMessageBox.StandardButton.Yes, QMessageBox.StandardButton.Cancel,
        ]):
            self.window._preset_browser._on_delete()
        self.assertIsNotNone(self.conn.execute("SELECT id FROM presets WHERE id=?", (self.ids[0],)).fetchone())
        self.assertTrue(self.panel.is_dirty())


if __name__ == "__main__":
    unittest.main()
