from __future__ import annotations

import json
import time
from pathlib import Path
from unittest.mock import patch


def wait(app, condition, timeout=30):
    from PyQt6.QtTest import QTest
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        app.processEvents()
        if condition():
            return
        QTest.qWait(20)
    raise AssertionError("UI operation timed out")


def run(a):
    from PyQt6.QtCore import QTime, QTimer, Qt
    from PyQt6.QtGui import QFont
    from PyQt6.QtTest import QTest
    from PyQt6.QtWidgets import QApplication, QPushButton
    from src.core.database import save_preset, get_setting, set_setting
    from src.ui.main_window import MainWindow
    from src.ui.dialogs import ProcessDialog, SettingsDialog
    from src.ui.dialogs.preflight_dialog import PreflightDialog
    from src.ui.dialogs.track_dialog import TrackDialog
    from src.ui.theme import APP_QSS

    app = QApplication.instance() or QApplication([])
    app.setQuitOnLastWindowClosed(False)
    app.setStyle("Fusion")
    app.setFont(QFont("Microsoft YaHei UI", 9))
    app.setStyleSheet(APP_QSS)
    a.app = app
    media_id = a.import_media(a.fixtures["base"])
    a.import_media(a.fixtures["hdr"])
    preset_name = "\u964d\u566a\u5b9e\u6d4b - OpenCL"
    params = {"algo": "nlmeans_opencl", "codec": "hevc_nvenc", "cq": 26,
              "params": {"s": 1.0, "p": 7, "pc": 7, "r": 15, "rc": 15}}
    save_preset(a.conn, preset_name, "denoise", json.dumps(params))
    a.conn.commit()
    preset_id = a.conn.execute("SELECT id FROM presets WHERE name=?", (preset_name,)).fetchone()[0]
    window = MainWindow()
    window.show()

    def capture(widget, path):
        QTest.qWait(100)
        assert widget.grab().save(str(path)), f"Screenshot failed: {path}"

    def right_mode(index):
        window._show_workspace(index)

    try:
        a.case("ui.startup_with_real_tool_detection", lambda: wait(app, lambda: window._tool_status is not None))

        def roundtrip(name, params):
            dialog = ProcessDialog(a.conn, media_id=media_id)
            try:
                dialog._apply_params(params)
                actual = dialog._collect_params()
                for key, value in params.items():
                    assert actual.get(key) == value, f"{name}: {key}: {actual.get(key)!r} != {value!r}"
                dialog._preset_name_edit.setText("acceptance-" + name)
                dialog._on_accept()
                row = a.conn.execute("SELECT * FROM presets WHERE name=?", ("acceptance-" + name,)).fetchone()
                assert row is not None
                assert json.loads(row["params"]) == actual
                return {"operation": row["operation"], "saved_and_restored": True}
            finally:
                dialog.close()

        for name, preset in (
            ("remux", {"keep_subtitles": False, "keep_attachments": False, "keep_chapters": False, "output_stem": "chosen-name"}),
            ("transcode", {"codec": "libx265", "cq": 31}),
            ("downsample", {"codec": "hevc_nvenc", "cq": 27, "resolution": "192:-2", "use_gpu_scale": False}),
            ("default_tracks", {"default_audio_lang": "chi", "default_subtitle_lang": "none"}),
            ("hard_subtitle", {"mode": "hard", "codec": "libx265", "cq": 29, "tracks": [{"path": str(a.fixtures["ass"]), "language": "chi", "track_name": "Chinese", "is_default": True}]}),
            ("combined", {"algo": "hqdn3d", "resolution": "192:-2", "only_downscale": True, "codec": "hevc_nvenc", "cq": 25,
                          "mode": "soft", "tracks": [{"path": str(a.fixtures["srt"]), "language": "chi", "track_name": "Chinese"}],
                          "audio_mode": "aac_stereo", "hdr_mode": "preserve", "default_audio_lang": "chi",
                          "keep_attachments": False, "require_subtitles": True, "config_version": 2}),
        ):
            a.case("ui.preset_roundtrip_" + name, lambda n=name, p=preset: roundtrip(n, p))

        for algo in ("hqdn3d", "nlmeans_opencl", "bm3d_basic", "bm3d_final", "bm3d", "vbm3d", "knlm_cl", "mvtools"):
            def from_ui(algo=algo):
                dialog = ProcessDialog(a.conn, media_id=media_id)
                try:
                    dialog._apply_params({"algo": algo, "codec": "hevc_nvenc"})
                    collected = dialog._collect_params()
                    _, info = a.run_job(a.fixtures["base"], "denoise", collected)
                    assert float(info["format"]["duration"]) > 2.8
                    return {"algorithm": algo, "collected_params": collected}
                finally:
                    dialog.close()
            a.case("ui.execute_collected_" + algo, from_ui)

        def settings():
            dialog = SettingsDialog(a.conn)
            dialog._max_workers_spin.setValue(3)
            dialog._h265_cq_spin.setValue(999)
            assert dialog._h265_cq_spin.value() == 51
            dialog._h265_cq_spin.setValue(26)
            dialog._tmdb_lang_combo.setCurrentIndex(dialog._tmdb_lang_combo.findData("en-US"))
            dialog._save()
            assert get_setting(a.conn, "max_workers") == "3"
            again = SettingsDialog(a.conn)
            try:
                assert again._max_workers_spin.value() == 3
                assert again._tmdb_lang_combo.currentData() == "en-US"
            finally:
                again.close()
            return {"settings_persisted": True}
        a.case("ui.settings_save_and_reload", settings)

        def gpu_default():
            old = get_setting(a.conn, "use_gpu")
            set_setting(a.conn, "use_gpu", "0")
            a.conn.commit()
            dialog = ProcessDialog(a.conn, media_id=media_id)
            try:
                assert dialog._codec_combo.currentData() == "libx265", "GPU preference does not affect new presets"
            finally:
                dialog.close()
                set_setting(a.conn, "use_gpu", old or "1")
                a.conn.commit()
            return {"cpu_default_applied": True}
        a.case("ui.gpu_default_preference", gpu_default)

        def queue():
            dispatcher = window._dispatcher
            dispatcher.set_paused(True)
            dispatcher.dispatch(media_id, "remux", {})
            dispatcher.dispatch(media_id, "transcode", {"codec": "hevc_nvenc"})
            pending = [r[0] for r in a.conn.execute("SELECT id FROM processing_jobs WHERE status='pending'")]
            assert len(pending) == 2 and window._job_queue.active_count() == 0
            dispatcher.start_all_pending()
            wait(app, lambda: window._job_queue.active_count() == 0)
            assert all(a.conn.execute("SELECT status FROM processing_jobs WHERE id=?", (jid,)).fetchone()[0] == "done" for jid in pending)
            dispatcher.set_paused(False)
            dispatcher.delete_job(pending[0])
            assert a.conn.execute("SELECT 1 FROM processing_jobs WHERE id=?", (pending[0],)).fetchone() is None
            return {"batch_jobs_completed": len(pending), "delete_completed_job": True}
        a.case("ui.queue_pause_start_batch_and_delete", queue)

        def pause_backlog():
            window._job_queue.set_max_workers(1)
            ids = []
            try:
                for _ in range(3):
                    window._dispatcher.dispatch(media_id, "transcode", {"codec": "hevc_nvenc", "cq": 26})
                    ids.append(a.conn.execute("SELECT MAX(id) FROM processing_jobs").fetchone()[0])
                window._job_panel._pause_btn.click()
                assert window._job_queue.is_paused
                wait(app, lambda: window._job_queue.active_count() == 0)
                assert a.conn.execute("SELECT status FROM processing_jobs WHERE id=?", (ids[0],)).fetchone()[0] == "done"
                assert window._job_queue.pending_count() == 2
                assert all(a.conn.execute("SELECT status FROM processing_jobs WHERE id=?", (jid,)).fetchone()[0] == "pending" for jid in ids[1:])
                window._job_panel._pause_btn.click()
                assert not window._job_queue.is_paused
                wait(app, lambda: window._job_queue.active_count() == 0)
                assert all(a.conn.execute("SELECT status FROM processing_jobs WHERE id=?", (jid,)).fetchone()[0] == "done" for jid in ids)
            finally:
                window._job_queue.set_max_workers(2)
            return {"current_job_completed": True, "backlog_waited_for_resume": 2}
        a.case("ui.pause_existing_backlog", pause_backlog)

        def retry_cancelled():
            dispatcher = window._dispatcher
            dispatcher.set_paused(True)
            dispatcher.dispatch(media_id, "remux", {})
            original_id = a.conn.execute("SELECT MAX(id) FROM processing_jobs").fetchone()[0]
            dispatcher.cancel_job(original_id)
            wait(app, lambda: not window._job_queue.contains(original_id))
            original = dict(a.conn.execute("SELECT * FROM processing_jobs WHERE id=?", (original_id,)).fetchone())
            assert original["status"] == "cancelled"
            retry_id = dispatcher.retry_job(original_id)
            assert retry_id != original_id
            window._job_panel._start_all_btn.click()
            assert not window._job_panel._pause_btn.isChecked()
            wait(app, lambda: window._job_queue.active_count() == 0)
            retry = a.conn.execute("SELECT * FROM processing_jobs WHERE id=?", (retry_id,)).fetchone()
            assert retry["status"] == "done", retry["error_msg"]
            output = Path(retry["output_path"])
            assert output.is_file()
            assert dict(a.conn.execute("SELECT * FROM processing_jobs WHERE id=?", (original_id,)).fetchone()) == original
            dispatcher.delete_job(retry_id)
            assert output.is_file()
            assert a.conn.execute("SELECT 1 FROM processing_jobs WHERE id=?", (retry_id,)).fetchone() is None
            return {"retry_completed": True, "original_history_retained": True, "output_not_deleted": True}
        a.case("ui.cancel_retry_and_keep_output", retry_cancelled)

        def delete_active():
            window._dispatcher.dispatch(media_id, "transcode", {"codec": "libx265", "cq": 26})
            job_id = a.conn.execute("SELECT MAX(id) FROM processing_jobs").fetchone()[0]
            window._dispatcher.delete_job(job_id)
            assert a.conn.execute("SELECT 1 FROM processing_jobs WHERE id=?", (job_id,)).fetchone() is not None
            wait(app, lambda: not window._job_queue.contains(job_id))
            assert a.conn.execute("SELECT 1 FROM processing_jobs WHERE id=?", (job_id,)).fetchone() is None
            assert not window._dispatcher._deleting
            return {"delete_waited_for_worker": True}
        a.case("ui.delete_active_job_after_cleanup", delete_active)

        def submit_draft():
            window._on_media_multi_selected([media_id])
            window._preset_browser.set_current_preset(preset_id)
            panel = window._preset_param_panel
            editor = panel._editor
            saved = a.conn.execute("SELECT params FROM presets WHERE id=?", (preset_id,)).fetchone()[0]
            window._dispatcher.set_paused(True)
            editor._cq_spin.setValue(19)
            assert window._preview_panel._params["cq"] == 19
            review = {"accepted": False, "errors": [], "ended": False}
            review_deadline = time.monotonic() + 30
            def confirm_preflight():
                if review["ended"]:
                    return
                dialog = app.activeModalWidget()
                if time.monotonic() > review_deadline:
                    review["errors"].append("Preflight dialog timed out")
                    if dialog is not None:
                        dialog.reject()
                    return
                if (not isinstance(dialog, PreflightDialog) or dialog.worker.isRunning()
                        or not dialog.inspection_complete):
                    QTimer.singleShot(20, confirm_preflight)
                    return
                review["errors"] = [item.errors for item in dialog.items if item.errors]
                if review["errors"] or not dialog.items:
                    dialog.reject()
                    return
                dialog.confirm.setChecked(True)
                review["accepted"] = dialog.submit.isEnabled()
                dialog.submit.click()
            QTimer.singleShot(20, confirm_preflight)
            window._process_btn.click()
            review["ended"] = True
            assert review["accepted"], review
            job = a.conn.execute("SELECT * FROM processing_jobs ORDER BY id DESC LIMIT 1").fetchone()
            assert job["status"] == "pending" and json.loads(job["params"])["cq"] == 19
            editor._cq_spin.setValue(31)
            assert json.loads(a.conn.execute("SELECT params FROM processing_jobs WHERE id=?", (job["id"],)).fetchone()[0])["cq"] == 19
            assert a.conn.execute("SELECT params FROM presets WHERE id=?", (preset_id,)).fetchone()[0] == saved
            editor._cq_spin.setValue(26)
            assert not panel.is_dirty()
            window._dispatcher.start_all_pending()
            wait(app, lambda: window._job_queue.active_count() == 0)
            done = a.conn.execute("SELECT * FROM processing_jobs WHERE id=?", (job["id"],)).fetchone()
            assert done["status"] == "done", done["error_msg"]
            assert Path(done["output_path"]).is_file()
            window._dispatcher.set_paused(False)
            return {"draft_cq": 19, "preset_unchanged": True, "snapshot_executed": True}
        a.case("ui.execute_unsaved_draft_snapshot", submit_draft)

        def track_edit():
            dialog = TrackDialog(str(a.fixtures["base"]), a.ffprobe, {})
            try:
                wait(app, lambda: bool(dialog.rows) and not dialog.worker.isRunning())
                audio = [i for i, s in enumerate(dialog.rows) if s["codec_type"] == "audio"]
                assert len(audio) == 2
                dialog.table.item(audio[0], 6).setCheckState(Qt.CheckState.Unchecked)
                dialog.table.item(audio[1], 6).setCheckState(Qt.CheckState.Checked)
                dialog.table.item(audio[1], 5).setText("Chinese Main")
                dialog.table.selectRow(audio[1])
                dialog.up.click()
                dialog.accept()
                assert dialog.result() == dialog.DialogCode.Accepted
                editor = ProcessDialog(a.conn, media_id=media_id)
                try:
                    editor._apply_params({"algo": "hqdn3d", "codec": "hevc_nvenc", "resolution": "192:-2",
                                          "use_gpu_scale": False, "track_rules": dialog.rules,
                                          "audio_mode": "aac_stereo", "mode": "soft",
                                          "tracks": [{"path": str(a.fixtures["srt"]), "language": "chi"}]})
                    actual = editor._collect_params()
                    _, info = a.run_job(a.fixtures["base"], editor._derive_operation(), actual)
                    audio_out = [s for s in info["streams"] if s["codec_type"] == "audio"]
                    assert audio_out[0]["tags"]["title"] == "Chinese Main"
                    assert audio_out[0]["disposition"]["default"] == 1
                    assert all(s["channels"] == 2 and s["codec_name"] == "aac" for s in audio_out)
                    return {"reordered_audio": True, "one_picture_encode": True, "tracks": len(info["streams"])}
                finally:
                    editor.close()
            finally:
                dialog.close()
        a.case("ui.track_selection_composed_export", track_edit)

        for key in ("archive", "desktop", "mobile"):
            def template_export(key=key):
                from src.ui.panels.preset_param_panel import PresetParamPanel
                from src.services.processing_plan import colour_kind
                panel = PresetParamPanel()
                panel.set_connection(a.conn)
                try:
                    assert panel.load_template(key)
                    config = panel.current_configuration()
                    source = a.fixtures["base"] if key == "archive" else a.fixtures["hdr"]
                    _, info = a.run_job(source, config.operation, config.parameters())
                    assert colour_kind(info) == ("hdr10" if key == "desktop" else "sdr")
                    return {"template": key, "colour": colour_kind(info), "verified_export": True}
                finally:
                    panel.shutdown()
                    panel.close()
            a.case("ui.template_export_" + key, template_export)

        def batch_retry():
            bad = a.root / "fixtures" / "broken-batch.mkv"
            bad.write_bytes(b"synthetic invalid media")
            failed, _ = a.run_job(bad, "transcode", {"codec": "libx265", "_batch_id": "retry-fixture"}, expected="error")
            panel = window._job_panel
            window._dispatcher.set_paused(True)
            try:
                panel.refresh()
                panel._batch_filter.setCurrentIndex(panel._batch_filter.findData("retry-fixture"))
                assert panel._model.rowCount() == 1
                panel._retry_failed_btn.click()
                retry = a.conn.execute("SELECT * FROM processing_jobs WHERE retry_of=?", (failed["id"],)).fetchone()
                assert retry and retry["status"] == "pending"
                panel._retry_failed_btn.click()
                assert a.conn.execute("SELECT count(*) FROM processing_jobs WHERE retry_of=?", (failed["id"],)).fetchone()[0] == 1
            finally:
                window._dispatcher.set_paused(False)
            wait(app, lambda: not window._job_queue.contains(retry["id"]), 30)
            assert a.conn.execute("SELECT status FROM processing_jobs WHERE id=?", (retry["id"],)).fetchone()[0] == "error"
            panel._batch_filter.setCurrentIndex(0)
            return {"batch_filtered": True, "duplicate_retry_prevented": True, "history_retained": True}
        a.case("ui.batch_filter_failed_retry_and_history", batch_retry)

        def select_media(mid):
            from PyQt6.QtCore import Qt
            panel = window._media_list
            for row in range(panel._proxy.rowCount()):
                if panel._proxy.index(row, 0).data(Qt.ItemDataRole.UserRole) == mid:
                    panel._table.selectRow(row)
                    return
            raise AssertionError(f"Media {mid} is not visible")

        def library_filter():
            from PyQt6.QtTest import QSignalSpy
            panel = window._media_list
            panel.load_all()
            resets = QSignalSpy(panel._model.modelReset)
            panel._table.selectAll()
            assert len(window._selected_media_ids) == panel._proxy.rowCount() >= 2
            assert "混合" in window._selection_label.text()
            panel._set_filter("hdr", "HDR10")
            assert panel._proxy.rowCount() == 1
            panel._table.selectRow(0)
            chosen = panel.selected_ids()
            panel.load_all()
            assert panel.selected_ids() == chosen and len(resets) == 0
            panel._search.setText("no-such-film")
            assert not window._selected_media_ids and window._current_media_id is None
            assert not window._process_btn.isEnabled()
            panel._search.clear()
            panel._clear_filters()
            select_media(media_id)
            return {"mixed_sources": True, "filtered_selection_cleared": True, "incremental_refresh": True}
        a.case("ui.library_filter_selection_refresh", library_filter)

        def episode_filter():
            library = window._media_list
            library._episode_filter.setText("1-5,8,12")
            library._table.selectAll()
            assert library._proxy.rowCount() == 1 and window._selected_media_ids == [media_id]
            before = a.conn.execute("SELECT coalesce(max(id),0) FROM processing_jobs").fetchone()[0]
            review = {"ended": False, "accepted": False, "ids": []}
            deadline = time.monotonic() + 30

            def confirm():
                if review["ended"]:
                    return
                dialog = app.activeModalWidget()
                if time.monotonic() > deadline:
                    if dialog is not None:
                        dialog.reject()
                    return
                if not isinstance(dialog, PreflightDialog) or dialog.worker.isRunning() or not dialog.inspection_complete:
                    QTimer.singleShot(20, confirm)
                    return
                review["ids"] = [item.media_id for item in dialog.items]
                if review["ids"] != [media_id] or any(item.errors for item in dialog.items):
                    dialog.reject()
                    return
                dialog.confirm.setChecked(True)
                review["accepted"] = dialog.submit.isEnabled()
                dialog.submit.click()

            window._dispatcher.set_paused(True)
            try:
                QTimer.singleShot(20, confirm)
                window._process_btn.click()
                review["ended"] = True
                assert review["accepted"], review
                jobs = a.conn.execute("SELECT * FROM processing_jobs WHERE id>?", (before,)).fetchall()
                assert len(jobs) == 1 and jobs[0]["file_id"] == media_id and jobs[0]["status"] == "pending"
                library._episode_filter.setText("8")
                assert not window._selected_media_ids and not window._process_btn.isEnabled()
                library._episode_filter.setText("5-1")
                assert library._proxy.episode_error and library._proxy.rowCount() == 0
                assert not window._selected_media_ids and window._current_media_id is None
                library._clear_filters()
                assert library._proxy.rowCount() >= 3 and not window._selected_media_ids
                window._dispatcher.start_all_pending()
                wait(app, lambda: window._job_queue.active_count() == 0)
                result = a.conn.execute("SELECT * FROM processing_jobs WHERE id=?", (jobs[0]["id"],)).fetchone()
                assert result["status"] == "done" and Path(result["output_path"]).is_file(), dict(result)
            finally:
                review["ended"] = True
                library._clear_filters()
                window._dispatcher.set_paused(False)
                wait(app, lambda: window._job_queue.active_count() == 0)
            select_media(media_id)
            return {"only_filtered_episode_submitted": True, "real_export_completed": True,
                    "invalid_range_clears_selection": True, "clear_does_not_select_all": True}
        a.case("ui.episode_range_filter_and_submit", episode_filter)

        def parameter_navigation():
            editor = window._preset_param_panel._editor
            before = editor._collect_params()
            pages = editor._params_widget
            for index in range(pages.tabs.count()):
                pages.tabs.setCurrentIndex(index)
                app.processEvents()
                assert before == editor._collect_params()
            pages.ensureWidgetVisible(editor._sec_subtitle)
            assert pages.tabs.currentIndex() == 1 and editor._sec_subtitle._expanded
            pages.ensureWidgetVisible(editor._sec_denoise)
            assert pages.tabs.currentIndex() == 2
            assert before == editor._collect_params()
            return {"all_parameters_retained": True, "navigation_does_not_edit": True}
        a.case("ui.grouped_parameter_navigation", parameter_navigation)

        def invalid_preset():
            right_mode(1)
            from src.core.database import save_preset
            panel = window._preset_param_panel
            previous = panel._draft_state()
            editor = panel._editor
            save_preset(a.conn, "unsupported-version", "transcode", '{"config_version":999}')
            a.conn.commit()
            pid = a.conn.execute("SELECT id FROM presets WHERE name='unsupported-version'").fetchone()[0]
            with patch.object(panel, "confirm_discard", return_value=True):
                assert not panel.load_preset(pid)
            assert panel._editor is editor and panel._draft_state() == previous
            assert "999" in panel._status_lbl.text() and panel._status_lbl.isVisible(), panel._status_lbl.text()
            return {"unsupported_version_rejected": True, "draft_retained": True}
        a.case("ui.invalid_preset_retains_draft", invalid_preset)
        window._preset_param_panel._update_actions()

        def diagnostics():
            from PyQt6.QtWidgets import QFileDialog
            path = a.root / "diagnostics.json"
            with patch.object(QFileDialog, "getSaveFileName", return_value=(str(path), "JSON")):
                window._on_export_diagnostics()
            data = json.loads(path.read_text())
            assert data["capabilities"]["ffmpeg_ok"]
            assert "source" not in data and str(a.root) not in path.read_text()
            with patch.object(QFileDialog, "getSaveFileName", return_value=("", "")):
                window._on_export_diagnostics()
            return {"redacted_file_exported": True, "cancel_is_noop": True}
        a.case("ui.redacted_diagnostics_export", diagnostics)

        def cached_detection():
            from src.services.tool_finder import detect_tools
            wait(app, lambda: not window._detect_worker.isRunning())
            with patch("src.workers.tool_detect_worker.detect_tools", wraps=detect_tools) as probe:
                window._start_tool_detection()
                worker = window._detect_worker
                wait(app, lambda: not worker.isRunning())
                assert worker.cache_hit
                probe.assert_not_called()
            return {"real_probe_cache_reused": True}
        a.case("ui.cached_tool_detection", cached_detection)

        def preview_cache():
            from src.services.resource_budget import RESOURCE_BUDGET
            panel = window._preview_panel
            right_mode(1)
            panel.set_target(media_id, "denoise", params, preset_name)
            panel._time_edit.setTime(QTime(0, 0, 1))
            lease = RESOURCE_BUDGET.try_acquire({"gpu"}, preview=True)
            assert lease is not None
            try:
                panel._on_refresh()
                wait(app, lambda: RESOURCE_BUDGET.waiting_preview["gpu"] > 0)
                assert not panel._last_proc
                panel.set_target(media_id, "remux", {}, "Cache acceptance")
                wait(app, lambda: not panel.is_rendering())
                assert not panel._last_proc
            finally:
                lease.release()
            previous = None
            for _ in range(3):
                panel._on_refresh()
                wait(app, lambda: panel._refresh_btn.isEnabled() and not panel.is_rendering(), 30)
                assert panel._last_proc and Path(panel._last_proc).is_file()
                assert not panel._last_diff
                assert len(list(Path(panel._tmp_dir).glob("frames_*"))) == 1
                assert len(list(Path(panel._tmp_dir).rglob("*.png"))) == 2
                assert not list(Path(panel._tmp_dir).rglob("scratch_*"))
                if previous:
                    assert not Path(previous).exists()
                previous = panel._last_proc
            return {"one_frame_set": True, "lazy_difference": True, "resource_wait_cancellable": True,
                    "stale_source_result_ignored": True, "scratch_removed": True}
        a.case("ui.preview_cache_and_resource_cancellation", preview_cache)

        def viewport(width, height):
            directory = a.root / "screenshots" / f"{width}x{height}"
            directory.mkdir(parents=True)
            window.resize(width, height)
            right_mode(0)
            select_media(media_id)
            capture(window, directory / "01-main-window.png")
            window._presets.refresh()
            with patch.object(window._preset_param_panel, "confirm_discard", return_value=True):
                window._preset_browser.set_current_preset(preset_id)
                window._on_preset_selected(preset_id)
            app.processEvents()
            assert window._workspace.currentIndex() == 0
            editor = window._preset_param_panel._editor
            assert editor is not None
            right_mode(1)
            editor._sec_denoise.set_expanded(True)
            editor._params_widget.ensureWidgetVisible(editor._sec_denoise, 0, 20)
            capture(window, directory / "02-preset-editor.png")
            panel = window._preview_panel
            right_mode(1)
            assert panel._params == window._preset_param_panel.current_configuration().parameters()
            panel._time_edit.setTime(QTime(0, 0, 1))
            panel._refresh_btn.click()
            wait(app, lambda: panel._refresh_btn.isEnabled(), 60)
            assert panel._last_proc and Path(panel._last_proc).is_file(), panel._status_lbl.text()
            assert panel._diff_btn.isEnabled()
            assert not panel._last_diff and not list(Path(panel._tmp_dir).rglob("diff*.png"))
            capture(window, directory / "03-preview-panel.png")
            retained = panel._last_proc
            panel.set_target(media_id, panel._operation, {**panel._params, "cq": 25}, preset_name)
            assert panel._stale and panel._last_proc == retained and not panel._diff_btn.isEnabled()
            capture(window, directory / "27-preview-stale.png")
            panel.set_target(media_id, window._preset_param_panel.current_configuration().operation,
                             window._preset_param_panel.current_configuration().parameters(), preset_name)
            panel._refresh_btn.click()
            wait(app, lambda: not panel.is_rendering() and panel._refresh_btn.isEnabled(), 60)
            assert not panel._stale and panel._diff_btn.isEnabled()
            for index in (2, 1, 0):
                panel._zoom_combo.setCurrentIndex(index)
                panel._zoom_combo.activated.emit(index)
                app.processEvents()
            panel._diff_btn.click()
            wait(app, lambda: bool(panel._last_diff) and not panel.is_rendering(), 30)
            assert Path(panel._last_diff).is_file()
            capture(window, directory / "05-difference.png")
            panel._diff_btn.click()
            right_mode(2)
            window._job_panel.refresh()
            capture(window, directory / "04-queue.png")
            dialog = ProcessDialog(a.conn, media_id=media_id)
            try:
                dialog._apply_params(params)
                dialog.resize(width - 80, height - 80)
                dialog.show()
                dialog._time_edit.setTime(QTime(0, 0, 1))
                dialog._on_refresh_preview()
                wait(app, lambda: dialog._refresh_btn.isEnabled() and not dialog.is_preview_running(), 60)
                assert dialog._last_proc and not dialog._last_diff
                dialog._diff_btn.click()
                wait(app, lambda: bool(dialog._last_diff) and not dialog.is_preview_running(), 30)
                dialog._diff_btn.click()
                capture(dialog, directory / "06-process-dialog.png")
            finally:
                dialog.close()
            settings_dialog = SettingsDialog(a.conn)
            try:
                settings_dialog.show()
                capture(settings_dialog, directory / "07-settings.png")
            finally:
                settings_dialog.close()
            review_rows = [{"id": media_id, "path": str(a.fixtures["mp4"]), "title": ""},
                           {"id": -1, "path": str(a.root / "missing.mkv"), "title": ""}]
            review = PreflightDialog(review_rows, "remux", {"require_subtitles": True}, a.ffprobe,
                                     output_root=str(a.root / "review-output"), mkvmerge=a.tool_status["mkvmerge"])
            try:
                review.resize(width - 120, height - 100)
                review.show()
                wait(app, lambda: bool(review.items) and not review.worker.isRunning())
                assert not review.items[0].errors and review.items[0].warnings
                assert review.items[1].errors
                assert len(review.selected_items()) == 1 and not review.submit.isEnabled()
                capture(review, directory / "08-preflight.png")
                review.confirm.setChecked(True)
                assert review.submit.isEnabled()
            finally:
                review.close()
            tracks = TrackDialog(str(a.fixtures["base"]), a.ffprobe, {})
            try:
                tracks.resize(width - 160, height - 160)
                tracks.show()
                wait(app, lambda: bool(tracks.rows) and not tracks.worker.isRunning())
                capture(tracks, directory / "09-track-editor.png")
            finally:
                tracks.close()
            from src.ui.process_editor import ProcessEditor
            from src.services.workflow_templates import workflow_template
            mobile = ProcessEditor(a.conn, media_id=media_id)
            try:
                mobile._apply_params(workflow_template("mobile")[2])
                mobile._sec_remux.set_expanded(True)
                mobile._params_widget.ensureWidgetVisible(mobile._sec_remux)
                mobile.resize(width - 260, height - 160)
                mobile.show()
                capture(mobile, directory / "10-mobile-settings.png")
            finally:
                mobile.close()
            right_mode(0)
            library = window._media_list
            library._set_filter("hdr", "HDR10")
            library._table.selectRow(0)
            capture(window, directory / "11-library-filter.png")
            library._clear_filters()
            select_media(media_id)
            right_mode(1)
            invalid_preset()
            capture(window, directory / "12-preset-load-error.png")
            window._preset_param_panel._update_actions()
            with patch.object(window._preset_param_panel, "confirm_discard", return_value=True):
                window._preset_param_panel.load_preset(None, new=True)
            editor = window._preset_param_panel._editor
            timed = {"mode": "hard", "codec": "libx265", "tracks": [{"path": str(a.fixtures["srt"])}],
                     "subtitle_timing": {"offset_ms": 500, "fps_in": "24000/1001", "fps_out": "25"}}
            editor._apply_params(timed)
            editor._sec_subtitle.set_expanded(True)
            editor._params_widget.ensureWidgetVisible(editor._sec_subtitle, 0, 10)
            assert window._preset_param_panel.current_configuration().parameters()["subtitle_timing"] == timed["subtitle_timing"]
            assert window._process_btn.isEnabled()
            right_mode(1)
            panel._time_edit.setTime(QTime(0, 0, 1))
            panel._refresh_btn.click()
            wait(app, lambda: panel._refresh_btn.isEnabled() and not panel.is_rendering(), 60)
            assert panel._last_proc and Path(panel._last_proc).is_file(), panel._status_lbl.text()
            editor._params_widget.ensureWidgetVisible(editor._sub_fps_out, 0, 25)
            capture(window, directory / "13-subtitle-timing.png")
            editor._sub_fps_out.clear()
            assert not window._process_btn.isEnabled() and not panel._operation
            editor._params_widget.ensureWidgetVisible(editor._sub_timing_status, 0, 15)
            capture(window, directory / "14-subtitle-timing-error.png")
            with patch.object(window._preset_param_panel, "confirm_discard", return_value=True):
                window._preset_param_panel.load_preset(preset_id)
            right_mode(0)
            library._episode_filter.setText("1-5,8,12")
            select_media(media_id)
            assert library._proxy.rowCount() == 1 and window._process_btn.isEnabled()
            capture(window, directory / "15-episode-range.png")
            library._episode_filter.setText("5-1")
            assert library._proxy.rowCount() == 0 and not window._process_btn.isEnabled()
            capture(window, directory / "16-episode-range-error.png")
            library._clear_filters()
            select_media(media_id)
            from src.ui.dialogs.subtitle_match_dialog import SubtitleMatchDialog
            from src.services.subtitle_matching import source_key
            match_folder = a.root / f"matching-ui-{width}"
            match_folder.mkdir()
            (match_folder / "Film.S01E01.eng.srt").write_text("sample", encoding="utf-8")
            (match_folder / "Film.S01E01.eng.ass").write_text("sample", encoding="utf-8")
            (match_folder / "AnotherShow.S01E01.chi.srt").write_text("sample", encoding="utf-8")
            match = SubtitleMatchDialog([str(a.fixtures["base"]), str(a.fixtures["base"].with_name("Film.S01E02.mkv"))], str(match_folder))
            try:
                match.resize(width - 120, height - 120)
                match.show()
                wait(app, lambda: bool(match.candidates) and not match.worker.isRunning())
                assert not match.save.isEnabled()
                capture(match, directory / "17-subtitle-match-review.png")
                match.table.item(1, 0).setCheckState(Qt.CheckState.Checked)
                match.confirm.click()
                match.media.setCurrentCell(1, 0)
                assert match.table.rowCount() == 0
                match.confirm.click()
                assert match.save.isEnabled()
                capture(match, directory / "18-subtitle-match-confirmed.png")
                match.accept()
                assert len(match.overrides[source_key(str(a.fixtures["base"]))]) == 1
                assert match.overrides[source_key(str(a.fixtures["base"].with_name("Film.S01E02.mkv")))] == []
                editor = window._preset_param_panel._editor
                editor._apply_params({"mode": "soft", "subtitle_overrides": match.overrides})
                assert editor._collect_params()["subtitle_overrides"] == match.overrides
            finally:
                match.close()
            from src.ui.dialogs.subtitle_text_dialog import SubtitleTextDialog
            legacy = match_folder / "Film.S01E01.big5.srt"
            legacy.write_bytes("1\n00:00:00,500 --> 00:00:02,500\n\u4e2d\u6587\u5b57\u5e55\n".encode("big5"))
            text_dialog = SubtitleTextDialog({"path": str(legacy)})
            try:
                text_dialog.resize(width - 220, height - 160)
                text_dialog.show()
                wait(app, lambda: not text_dialog.worker.isRunning() and text_dialog.encoding.isEnabled())
                assert not text_dialog.save.isEnabled() and text_dialog.document is None
                capture(text_dialog, directory / "19-subtitle-encoding-unconfirmed.png")
                text_dialog.encoding.setCurrentIndex(text_dialog.encoding.findData("big5"))
                wait(app, lambda: not text_dialog.worker.isRunning() and text_dialog.document is not None)
                assert text_dialog.model.events[0].plaintext == "\u4e2d\u6587\u5b57\u5e55"
                assert text_dialog.save.isEnabled()
                capture(text_dialog, directory / "20-subtitle-encoding-preview.png")
                text_dialog.accept()
                assert text_dialog.track["encoding"] == "big5"
                editor._apply_params({"tracks": [text_dialog.track]})
                assert editor._collect_params()["tracks"][0]["encoding"] == "big5"
            finally:
                text_dialog.close()
            from .subtitle_calibration_ui import capture_workflows
            capture_workflows(a, app, editor, directory, width, height, capture, wait)
            from .ui_audit import capture_blocks
            capture_blocks(a, app, window, directory, width, height, capture, wait)
            with patch.object(window._preset_param_panel, "confirm_discard", return_value=True):
                window._preset_param_panel.load_preset(None)
                window._preset_param_panel.load_preset(preset_id)
            return {"screenshots": str(directory.relative_to(a.root)), "actual_render": True}
        for size in ((1280, 720), (1400, 860)):
            a.case(f"ui.workflow_{size[0]}x{size[1]}", lambda s=size: viewport(*s))
    finally:
        # Test drafts are disposable, including when a case aborts before reset.
        with patch.object(window._preset_param_panel, "confirm_discard", return_value=True):
            window.close()
        wait(app, lambda: not window.isVisible())
