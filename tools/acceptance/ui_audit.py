"""Full block inventory; screenshots are evidence for a separate visual review."""
from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch


def capture_blocks(a, app, window, directory, width, height, capture, wait):
    from PyQt6.QtCore import QPoint, QPointF, QTime, QTimer, Qt
    from PyQt6.QtGui import QWheelEvent
    from PyQt6.QtWidgets import QToolButton
    from src.services.mpls_parser import MplsInfo
    from src.ui.dialogs import SettingsDialog, DenoisePreviewDialog
    from src.ui.dialogs.playlist_dialog import PlaylistDialog
    from src.ui.dialogs.process_dialog import ProcessDialog

    shots = []

    def shot(widget, name):
        path = directory / ("audit-" + name + ".png")
        capture(widget, path)
        shots.append({"file": path.name, "logical_size": [widget.width(), widget.height()],
                      "device_pixel_ratio": widget.devicePixelRatioF()})

    def menu_shot(menu, name, origin):
        menu.popup(origin)
        app.processEvents()
        shot(menu, name)
        menu.hide()

    def fixed_zoom_shot(owner, views, button, name, surface=None):
        owner._time_edit.setTime(QTime(0, 0, 1))
        owner._zoom_combo.setCurrentIndex(2)
        owner._zoom_combo.activated.emit(2)
        with patch("PyQt6.QtWidgets.QMessageBox.critical") as error, patch("PyQt6.QtWidgets.QMessageBox.warning") as warning:
            button.click()
            wait(app, lambda: error.called or warning.called or (
                button.isEnabled() and owner._worker is not None and not owner._worker.isRunning()), 60)
            assert not error.called and not warning.called, (error.call_args, warning.call_args)
        assert owner._zoom_combo.currentIndex() == 2
        assert all(view._item is not None and view.transform().m11() == 4.0 for view in views)
        shot(surface if surface is not None else owner, name)
        owner._zoom_combo.setCurrentIndex(0)
        owner._zoom_combo.activated.emit(0)

    def select_media(path):
        media_id = a.import_media(path)
        for row in range(library._proxy.rowCount()):
            index = library._proxy.mapToSource(library._proxy.index(row, 0))
            if library._model._rows[index.row()]["id"] == media_id:
                library._table.selectRow(row)
                return
        raise AssertionError("Audit media must be selected through the real table")

    def modal_shot(open_modal, name):
        errors = []

        def capture_modal():
            dialog = app.activeModalWidget()
            try:
                assert dialog is not None
                shot(dialog, name)
            except Exception as exc:
                errors.append(exc)
            finally:
                if dialog is not None:
                    dialog.reject()

        QTimer.singleShot(150, capture_modal)
        open_modal()
        if errors:
            raise errors[0]

    window._show_workspace(0)
    library = window._media_list
    for index, action in enumerate(window.menuBar().actions()):
        menu_shot(action.menu(), f"menu-{index}", window.mapToGlobal(QPoint(30, 30)))
    add_media = next(button for button in window.findChildren(QToolButton) if button.text() == "添加媒体")
    menu_shot(add_media.menu(), "add-media-menu", add_media.mapToGlobal(QPoint(0, add_media.height())))
    menu_shot(library._filter_button.menu(), "media-filter-menu", window.mapToGlobal(QPoint(400, 160)))
    for index, action in enumerate(library._filter_button.menu().actions()):
        if action.menu():
            menu_shot(action.menu(), f"media-filter-{index}", window.mapToGlobal(QPoint(400, 160)))
    library._search.setText("absent-file-name")
    shot(window, "library-empty-results")
    library._search.clear()
    library._clear_filters()
    select_media(a.fixtures["hdr"])
    shot(window, "library-hdr-tracks")
    select_media(a.fixtures["base"])
    window._library._tree.expandAll()
    shot(window, "library-directory-and-tracks")
    folder = str(a.fixtures["base"].parent)
    node = window._library._nodes[folder]
    index = window._library._proxy.mapFromSource(node.index())
    window._library._tree.setCurrentIndex(index)
    window._library._on_clicked(index)
    select_media(a.fixtures["base"])
    window._refresh_all()
    window._refresh_all()
    assert window._library._nodes[folder] is node
    assert window._media_list.selected_ids() == [a.import_media(a.fixtures["base"])]
    shot(window, "library-after-refresh")
    modal_shot(window.menuBar().actions()[-1].menu().actions()[-1].trigger, "about")
    with patch("src.ui.main_window._ScanWorker.start"):
        window._run_scan([str(a.fixtures["base"])])
        window._on_scan_progress(1, 2, a.fixtures["base"].name)
        window._progress_dlg.show()
        shot(window._progress_dlg, "scan-progress")
        window._on_scan_finished(0)
    select_media(a.fixtures["base"])

    window._show_workspace(1)
    panel = window._preset_param_panel
    with patch.object(panel, "confirm_discard", return_value=True):
        panel.load_preset(None)
        window._preview_panel.clear()
        assert not window._process_action.isEnabled()
        shot(window, "configuration-empty")
        panel.load_preset(None, new=True)
    panel._name_edit.setText("Unsaved audit draft")
    modal_shot(panel.confirm_discard, "unsaved-configuration")
    editor = panel._editor
    menu_shot(panel._template_button.menu(), "workflow-templates", window.mapToGlobal(QPoint(220, 160)))
    menu_shot(window._output_root_btn.menu(), "output-root-menu", window.mapToGlobal(QPoint(760, height - 140)))
    sections = [(name, getattr(editor, "_sec_" + name)) for name in (
        "output", "encoder", "downsample", "remux", "subtitle", "default_tracks", "denoise", "bluray", "preset")]

    def section_shots(name, section):
        for _, other in sections:
            other.set_expanded(other is section)
        editor._params_widget.ensureWidgetVisible(section, 0, 0)
        app.processEvents()
        scroll = editor._params_widget.stack.currentWidget()
        bar = scroll.verticalScrollBar()
        step = max(120, scroll.viewport().height() - 90)
        positions = sorted(set([0, bar.maximum(), *range(0, bar.maximum(), step)]))
        for index, position in enumerate(positions):
            bar.setValue(position)
            shot(window, f"parameters-{name}-{index}")
        assert bar.value() == bar.maximum()

    editor._apply_params({"codec": "hevc_nvenc", "mode": "soft", "tracks": [{"path": str(a.fixtures["srt"])}]})
    for name, section in sections:
        if name not in {"denoise", "preset"}:
            section_shots(name, section)
    for index in range(editor._denoise_combo.count()):
        editor._denoise_combo.setCurrentIndex(index)
        section_shots("denoise-" + editor._denoise_combo.currentData(), editor._sec_denoise)
    # The legacy preset chooser is retained only in standalone editors.
    if not editor._sec_preset.isHidden():
        section_shots("preset", editor._sec_preset)
    editor._sec_subtitle._check.setChecked(True)
    for mode in ("hard", "soft"):
        editor._sub_mode.setCurrentIndex(editor._sub_mode.findData(mode))
        section_shots("subtitle-" + mode, editor._sec_subtitle)
    editor._apply_params({"default_audio_lang": "chi", "default_subtitle_lang": "none"})
    section_shots("default-only", editor._sec_default_tracks)
    section_shots("in-place-output", editor._sec_output)
    editor._apply_params({"codec": "hevc_nvenc"})
    preview = window._preview_panel
    fixed_zoom_shot(preview, (preview._orig_view, preview._proc_view), preview._refresh_btn,
                    "preview-fixed-zoom", window)
    window._preview_panel.clear("测试媒体不可读取。")
    shot(window, "preview-error")

    standalone = ProcessDialog(a.conn, a.import_media(a.fixtures["base"]))
    try:
        standalone.resize(width - 40, height - 60)
        standalone.show()
        standalone._params_widget.ensureWidgetVisible(standalone._sec_preset)
        shot(standalone, "standalone-preset-library")
        modal_shot(standalone._on_load_preset, "preset-load-chooser")
        modal_shot(standalone._on_delete_preset, "preset-delete-chooser")
        standalone._apply_params({"codec": "hevc_nvenc"})
        fixed_zoom_shot(standalone, (standalone._orig_view, standalone._proc_view), standalone._refresh_btn,
                        "standalone-fixed-zoom")
    finally:
        standalone.close()

    settings = SettingsDialog(a.conn)
    try:
        settings.resize(min(780, width - 140), min(560, height - 100))
        settings.show()
        tabs = getattr(settings, "_tabs", None)
        for index in range(tabs.count() if tabs else 1):
            if tabs:
                tabs.setCurrentIndex(index)
            shot(settings, f"settings-{index}")
    finally:
        settings.close()

    for name, rows in (("playlists", [MplsInfo("00001.mpls", 5400, ["00001.m2ts", "00002.m2ts"], 2),
                                      MplsInfo("00002.mpls", 120, ["00003.m2ts"], 1)]), ("playlists-empty", [])):
        dialog = PlaylistDialog(rows)
        try:
            dialog.resize(width - 240, height - 220)
            dialog.show()
            shot(dialog, name)
        finally:
            dialog.close()

    denoise = DenoisePreviewDialog(a.conn, str(a.fixtures["base"]), "hqdn3d", denoise_filter="hqdn3d")
    try:
        denoise.resize(width - 100, height - 100)
        denoise.show()
        shot(denoise, "denoise-empty")
        denoise._time_edit.setTime(QTime(0, 0, 1))
        denoise._extract_btn.click()
        wait(app, lambda: denoise._extract_btn.isEnabled() and not denoise._worker.isRunning(), 60)
        assert denoise._orig_view._item is not None and denoise._deno_view._item is not None
        shot(denoise, "denoise-rendered")
        fixed_zoom_shot(denoise, (denoise._orig_view, denoise._deno_view), denoise._extract_btn,
                        "denoise-fixed-zoom")
        denoise._zoom_combo.activated.emit(1)
        denoise._orig_view.wheelEvent(QWheelEvent(
            QPointF(40, 40), QPointF(40, 40), QPoint(), QPoint(0, 120),
            Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False))
        assert denoise._zoom_combo.placeholderText() == "118%"
        assert denoise._zoom_combo.currentIndex() == -1
        shot(denoise, "denoise-wheel-zoom")
        denoise._zoom_combo.activated.emit(0)
        denoise._on_error("测试错误：" + str(a.fixtures["base"]) + " 无法读取；源文件可能已移动。")
        shot(denoise, "denoise-error")
        assert denoise.width() <= width
    finally:
        denoise.close()

    window._show_workspace(2)
    queue = window._job_panel
    for index in range(queue._state_filter.count()):
        queue._state_filter.setCurrentIndex(index)
        if queue._model.rowCount():
            queue._table.selectRow(0)
        shot(window, "queue-filter-" + (queue._state_filter.currentData() or "all"))
    queue._state_filter.setCurrentIndex(0)
    queue._batch_filter.showPopup()
    app.processEvents()
    shot(queue._batch_filter.view().window(), "queue-batches")
    queue._batch_filter.hidePopup()
    # Presentation fixtures are not executable jobs and never enter the database.
    original = list(queue._model._rows)
    try:
        queue._model.load([{"id": -100-index, "operation": "transcode", "status": state,
                            "progress": progress, "file_path": str(a.fixtures["base"]),
                            "output_path": str(a.root / "output.mkv"), "log_path": ""}
                           for index, (state, progress) in enumerate((("running", 43), ("pending", 0),
                           ("done", 100), ("error", 27), ("cancelled", 12), ("cancelling", 25)))])
        queue._table.selectRow(0)
        shot(window, "queue-all-states")
        queue.set_paused(True)
        shot(window, "queue-paused")
    finally:
        queue.set_paused(False)
        queue._model.load(original)
        queue.refresh()
    with patch.object(panel, "confirm_discard", return_value=True):
        panel.load_preset(None)
    (directory / "audit-manifest.json").write_text(json.dumps(shots, ensure_ascii=False, indent=2), encoding="utf-8")
    return shots
