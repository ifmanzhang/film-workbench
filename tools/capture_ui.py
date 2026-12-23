"""Capture deterministic UI screenshots against a disposable demo database."""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def _seed_demo_db(db_path: Path) -> None:
    os.environ["FILM_DB_PATH"] = str(db_path)
    from src.core.database import init_db, get_connection, transaction, set_setting, save_preset

    db_path.parent.mkdir(parents=True, exist_ok=True)
    if db_path.exists():
        db_path.unlink()
    subtitle_dir = db_path.parent / "subtitles"
    subtitle_dir.mkdir(parents=True, exist_ok=True)
    for filename in ("Sample.Show.S01E01.chs.ass", "Sample.Show.S01E02.chs.ass"):
        (subtitle_dir / filename).write_text(
            "[Script Info]\nTitle: Film UI demo subtitle\n",
            encoding="utf-8",
        )

    init_db(db_path)
    conn = get_connection(db_path)
    with transaction(conn):
        for key, value in {
            "ffmpeg_path": r"C:\ffmpeg\bin\ffmpeg.exe",
            "mkvmerge_path": r"C:\Program Files\MKVToolNix\mkvmerge.exe",
            "mkvpropedit_path": r"C:\Program Files\MKVToolNix\mkvpropedit.exe",
            "output_dir": r"D:\Processed",
            "av1_nvenc_available": "1",
            "nlmeans_opencl_ok": "1",
            "vspipe_ok": "1",
            "vs_source_filter": "lsmas.LWLibavSource",
            "vs_bm3d_ok": "1",
            "vs_bm3dcuda_ok": "1",
            "vs_knlm_ok": "1",
            "vs_mv_ok": "1",
        }.items():
            set_setting(conn, key, value)

        media_rows = [
            (
                1,
                r"E:\Shows\Sample.Show.S01.2160p.HDR\S01E01.mkv",
                "示例剧集 S01E01 第一集",
                "mkv",
                3440.5,
                8_400_000_000,
            ),
            (
                2,
                r"E:\Shows\Sample.Show.S01.2160p.HDR\S01E02.mkv",
                "示例剧集 S01E02 第二集",
                "mkv",
                3022.2,
                7_900_000_000,
            ),
            (
                3,
                r"E:\Movies\Sample.Film.2160p\Sample.Film.mkv",
                "示例影片",
                "mkv",
                6970.0,
                32_000_000_000,
            ),
        ]
        for media_id, path, title, container, duration, size in media_rows:
            conn.execute(
                """INSERT INTO media_files
                   (id, path, title, media_type, duration_sec, file_size_bytes, container)
                   VALUES (?, ?, ?, 'movie', ?, ?, ?)""",
                (media_id, path, title, duration, size, container),
            )

        stream_rows = [
            (1, 0, "video", "HEVC", "und", "2160p HDR", 3440.5, 3840, 2160, None, None, 10, "HDR10", 1),
            (1, 1, "audio", "TrueHD Atmos", "eng", "English Atmos", 3440.5, None, None, 8, 48000, 24, None, 1),
            (1, 2, "audio", "E-AC-3", "chi", "中文配音", 3440.5, None, None, 6, 48000, 16, None, 0),
            (1, 3, "subtitle", "ASS", "chi", "简体中文", 3440.5, None, None, None, None, None, None, 1),
            (2, 0, "video", "HEVC", "und", "2160p HDR", 3022.2, 3840, 2160, None, None, 10, "Dolby Vision", 1),
            (2, 1, "audio", "E-AC-3", "eng", "English", 3022.2, None, None, 6, 48000, 16, None, 1),
            (2, 2, "subtitle", "SRT", "chi", "简体中文", 3022.2, None, None, None, None, None, None, 0),
            (3, 0, "video", "HEVC", "und", "2160p HDR", 6970.0, 3840, 2160, None, None, 10, "HDR10", 1),
            (3, 1, "audio", "DTS-HD MA", "eng", "English", 6970.0, None, None, 6, 48000, 24, None, 1),
            (3, 2, "subtitle", "PGS", "eng", "English SDH", 6970.0, None, None, None, None, None, None, 0),
        ]
        for row in stream_rows:
            conn.execute(
                """INSERT INTO media_streams
                   (media_id, stream_index, stream_type, codec, language, title,
                    duration_sec, width, height, channels, sample_rate, bit_depth,
                    hdr_format, is_default, raw_json)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '{}')""",
                row,
            )

        save_preset(
            conn,
            "清爽预览 - 硬字幕",
            "subtitle",
            json.dumps(
                {
                    "codec": "hevc_nvenc",
                    "cq": 26,
                    "mode": "hard",
                    "tracks": [
                        {
                            "path": str(subtitle_dir / "Sample.Show.S01E01.chs.ass"),
                            "language": "chi",
                            "track_name": "Sample Show S01E01 chs",
                        }
                    ],
                    "subtitle_folder": str(subtitle_dir),
                    "subtitle_default_lang": "chi",
                },
                ensure_ascii=False,
            ),
        )
        save_preset(
            conn,
            "默认轨道 - 中文",
            "set_default_tracks",
            '{"default_audio_lang":"chi","default_subtitle_lang":"chi"}',
        )
        save_preset(
            conn,
            "蓝光 Remux - ISO",
            "remux_bluray",
            '{"iso_path":"E:/Disc/Sample.iso"}',
        )

        for job_id, op, status, progress, file_id in [
            (1, "downsample", "running", 64, 1),
            (2, "set_default_tracks", "pending", 0, 2),
            (3, "remux", "done", 100, 3),
            (4, "subtitle", "error", 42, 1),
            (5, "transcode", "cancelled", 18, 2),
        ]:
            conn.execute(
                """INSERT INTO processing_jobs
                   (id, file_id, operation, params, command, status, progress)
                   VALUES (?, ?, ?, '{}', '[]', ?, ?)""",
                (job_id, file_id, op, status, progress),
            )
    conn.close()


def _process_events(app, count: int = 8) -> None:
    for _ in range(count):
        app.processEvents()


def _grab(app, window, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    _process_events(app)
    window.grab().save(str(path))


def _set_right_mode(window, mode_index: int) -> None:
    window._show_workspace(mode_index)


def _select_preset(app, window, preset_id: int, event_count: int = 12):
    from PyQt6.QtWidgets import QMessageBox

    # Discard only scripted demo edits; production UI still asks the user.
    with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Discard):
        window._preset_browser.set_current_preset(preset_id)
        window._on_preset_selected(preset_id)
    _process_events(app, event_count)
    return _current_editor(window)


def _current_editor(window):
    return window._preset_param_panel._editor


def _scroll_editor(editor, fraction: float | None = None) -> None:
    if editor is None:
        return
    scroll = editor._params_widget.verticalScrollBar()
    if fraction is None:
        scroll.setValue(scroll.maximum())
    else:
        scroll.setValue(int(scroll.maximum() * fraction))


def _show_bm3d_denoise_section(app, editor) -> None:
    if editor is None:
        return
    for attr in (
        "_sec_bluray",
        "_sec_remux",
        "_sec_downsample",
        "_sec_subtitle",
        "_sec_default_tracks",
    ):
        checkbox = getattr(getattr(editor, attr), "_check", None)
        if checkbox is not None:
            checkbox.setChecked(False)
    if editor._sec_denoise._check is not None:
        editor._sec_denoise._check.setChecked(True)
    editor._sec_denoise.set_expanded(True)
    idx = editor._denoise_combo.findData("bm3d_basic")
    if idx >= 0:
        editor._denoise_combo.setCurrentIndex(idx)
    editor._params_widget.ensureWidgetVisible(editor._sec_denoise, 0, 20)
    _process_events(app, 8)


def _capture_denoise_dialog(
    app,
    window,
    size_dir: Path,
    width: int,
    height: int,
) -> None:
    from src.ui.dialogs import DenoisePreviewDialog

    dialog = DenoisePreviewDialog(
        window._conn,
        r"E:\Shows\Sample.Show.S01.2160p.HDR\S01E01.mkv",
        "BM3D Basic",
        denoise_filter="nlmeans=s=3:p=7:r=15",
        parent=window,
    )
    try:
        dialog.resize(min(1100, width - 80), min(680, height - 80))
        dialog.show()
        _grab(app, dialog, size_dir / "13-denoise-preview-dialog.png")

        dialog._on_error("示例错误：无法读取测试视频。")
        _grab(app, dialog, size_dir / "14-denoise-preview-error.png")
    finally:
        dialog.close()
        _process_events(app, 4)


def _capture_process_dialog(
    app,
    window,
    size_dir: Path,
    width: int,
    height: int,
) -> None:
    from src.ui.dialogs import ProcessDialog

    dialog = ProcessDialog(
        window._conn,
        media_id=1,
        parent=window,
        preset_name="清爽预览 - 硬字幕",
    )
    try:
        dialog.resize(width - 80, height - 80)
        dialog.show()
        _grab(app, dialog, size_dir / "15-process-dialog.png")
    finally:
        dialog.close()
        _process_events(app, 4)


def _capture_viewport(app, main_window_cls, size_dir: Path, width: int, height: int) -> None:
    window = main_window_cls()
    try:
        from src.core.database import transaction

        # Keep one active demo row after startup recovery so queue screenshots
        # continue to cover running progress and cancellation controls.
        with transaction(window._conn):
            window._conn.execute(
                """UPDATE processing_jobs
                   SET status='running', progress=64, error_msg=NULL
                   WHERE id=1"""
            )
        window._job_panel.refresh()

        window.resize(width, height)
        window.show()
        _process_events(app, 12)

        _set_right_mode(window, 0)
        _grab(app, window, size_dir / "01-main-window.png")

        _set_right_mode(window, 1)
        window._preview_panel.clear()
        _grab(app, window, size_dir / "11-empty-preview.png")
        _set_right_mode(window, 0)

        window._on_media_selected(1)
        window._preset_browser.set_current_preset(1)
        _process_events(app, 12)
        _set_right_mode(window, 1)
        _grab(app, window, size_dir / "02-preset-editor.png")
        window._preset_param_panel._status_lbl.setText("保存失败：预设名不能为空。")
        _process_events(app, 8)
        _grab(app, window, size_dir / "12-preset-status-error.png")
        window._preset_param_panel._status_lbl.clear()
        editor = window._preset_param_panel._editor
        if editor is not None:
            editor._params_widget.ensureWidgetVisible(editor._sec_subtitle, 0, 20)
            _process_events(app, 8)
        _grab(app, window, size_dir / "09-subtitle-section.png")
        _show_bm3d_denoise_section(app, editor)
        _grab(app, window, size_dir / "10-denoise-section.png")

        _set_right_mode(window, 1)
        assert window._preview_panel._operation == "denoise"
        assert window._preset_param_panel.is_dirty()
        _grab(app, window, size_dir / "03-preview-panel.png")

        _set_right_mode(window, 2)
        _grab(app, window, size_dir / "04-queue.png")
        window._job_queue.set_paused(True)
        _grab(app, window, size_dir / "16-queue-paused.png")
        window._job_queue.set_paused(False)

        _set_right_mode(window, 1)
        editor = _select_preset(app, window, 3)
        _scroll_editor(editor, 0.92)
        _process_events(app, 8)
        _grab(app, window, size_dir / "05-bluray-section.png")

        _set_right_mode(window, 0)
        editor = _select_preset(app, window, 2)
        _grab(app, window, size_dir / "06-default-tracks-output.png")
        _scroll_editor(editor, 0.95)
        _process_events(app, 8)
        _grab(app, window, size_dir / "07-default-tracks-section.png")
        _scroll_editor(editor)
        _process_events(app, 8)
        _grab(app, window, size_dir / "08-default-tracks-coverage.png")

        _capture_denoise_dialog(app, window, size_dir, width, height)
        _capture_process_dialog(app, window, size_dir, width, height)
    finally:
        window.close()
        _process_events(app, 4)


def capture(out_dir: Path) -> None:
    db_path = out_dir / "demo" / "film_demo.db"
    os.environ["FILM_UI_TEST_MODE"] = "1"
    _seed_demo_db(db_path)

    from PyQt6.QtWidgets import QApplication
    from src.ui.main_window import MainWindow
    from src.ui.theme import APP_QSS

    app = QApplication.instance() or QApplication(sys.argv)
    app.setApplicationName("Film UI Capture")
    app.setStyleSheet(APP_QSS)

    for width, height in ((1400, 860), (1280, 720)):
        _capture_viewport(app, MainWindow, out_dir / f"{width}x{height}", width, height)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--out",
        default=str(ROOT / "artifacts" / "ui" / "baseline"),
        help="Screenshot output directory.",
    )
    args = parser.parse_args()
    capture(Path(args.out).resolve())


if __name__ == "__main__":
    main()
