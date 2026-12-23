"""Side-by-side before/after denoise preview dialog.

Extracts a single frame at a chosen time, applies the denoise filter (FFmpeg or
VapourSynth), and shows both images in synchronized, zoomable views.
"""
from __future__ import annotations

import tempfile

import sqlite3
from PyQt6.QtCore import Qt, QTime
from PyQt6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel,
    QPushButton, QTimeEdit, QComboBox,
)

from src.core.database import get_setting
from src.ui.preview_controls import bind_zoom_control
from src.ui.style_roles import set_hint_label, set_status_label
from src.ui.thread_lifecycle import stop_worker
from src.ui.widgets import _SyncView
from src.workers.frame_worker import FrameWorker as _FrameWorker

# ── Dialog ────────────────────────────────────────────────────────────────────

class DenoisePreviewDialog(QDialog):
    """Before/after frame comparison for FFmpeg or VapourSynth denoise."""

    def __init__(
        self,
        conn: sqlite3.Connection,
        video_path: str,
        preset_label: str = "",
        # FFmpeg mode
        denoise_filter: str = "",
        # VapourSynth mode
        vs_method: str = "",
        vs_method_params: dict | None = None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._conn = conn
        self._video_path = video_path
        self._preset_label = preset_label
        self._filter = denoise_filter
        self._vs_method = vs_method
        self._vs_method_params = vs_method_params or {}
        self._worker: _FrameWorker | None = None
        self._tmp_dir = tempfile.mkdtemp(prefix="film_preview_")
        self._preview_cleanup_done = False
        self._render_seq = 0

        self.setWindowTitle("降噪效果预览")
        self.setMinimumSize(900, 560)
        self._setup_ui()

    def _setup_ui(self) -> None:
        root = QVBoxLayout(self)

        # ── controls bar ──────────────────────────────────────────────────
        ctrl = QHBoxLayout()
        ctrl.addWidget(QLabel("时间点:"))

        self._time_edit = QTimeEdit()
        self._time_edit.setDisplayFormat("HH:mm:ss")
        self._time_edit.setTime(QTime(0, 1, 0))
        ctrl.addWidget(self._time_edit)

        self._extract_btn = QPushButton("提取帧")
        self._extract_btn.setProperty("role", "primary")
        self._extract_btn.clicked.connect(self._on_extract)
        ctrl.addWidget(self._extract_btn)

        ctrl.addSpacing(16)

        self._zoom_combo = QComboBox()
        self._zoom_combo.addItems(["适应", "100%", "400%"])
        self._zoom_combo.setAccessibleName("画面缩放")
        self._zoom_combo.setToolTip("画面缩放")
        self._zoom_combo.setFixedWidth(100)
        ctrl.addWidget(self._zoom_combo)

        ctrl.addStretch()

        self._status_label = QLabel("尚无预览")
        self._status_label.setWordWrap(True)
        self._status_label.setObjectName("denoisePreviewStatus")
        set_status_label(self._status_label)
        root.addLayout(ctrl)
        root.addWidget(self._status_label)

        # ── image views ───────────────────────────────────────────────────
        views = QHBoxLayout()

        self._orig_view = _SyncView()
        self._deno_view = _SyncView()
        self._orig_view.set_partner(self._deno_view)
        self._deno_view.set_partner(self._orig_view)
        bind_zoom_control(self._zoom_combo, self._orig_view, self._deno_view)

        left = QVBoxLayout()
        left.addWidget(QLabel("原始", alignment=Qt.AlignmentFlag.AlignCenter))
        left.addWidget(self._orig_view)
        views.addLayout(left)

        right_title = f"降噪后（{self._preset_label}）" if self._preset_label else "降噪后"
        right = QVBoxLayout()
        right.addWidget(QLabel(right_title, alignment=Qt.AlignmentFlag.AlignCenter))
        right.addWidget(self._deno_view)
        views.addLayout(right)

        root.addLayout(views, stretch=1)

        # ── hint ──────────────────────────────────────────────────────────
        self._hint_label = QLabel("滚轮缩放 · 拖拽平移 · 两侧同步")
        self._hint_label.setObjectName("denoisePreviewHint")
        self._hint_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        set_hint_label(self._hint_label)
        self._hint_label.hide()
        self._orig_view.setToolTip(self._hint_label.text())
        self._deno_view.setToolTip(self._hint_label.text())

        close_btn = QPushButton("关闭")
        close_btn.clicked.connect(self.accept)
        root.addWidget(close_btn, alignment=Qt.AlignmentFlag.AlignRight)

    # ── actions ───────────────────────────────────────────────────────────

    def _build_vs_params(self) -> dict | None:
        if not self._vs_method:
            return None
        vspipe = get_setting(self._conn, "vspipe_path") or "vspipe"
        source_filter = get_setting(self._conn, "vs_source_filter") or "lsmas.LWLibavSource"
        return {
            "vspipe": vspipe,
            "method": self._vs_method,
            "method_params": self._vs_method_params,
            "source_filter": source_filter,
        }

    def _on_extract(self) -> None:
        ffmpeg = get_setting(self._conn, "ffmpeg_path") or "ffmpeg"
        t = self._time_edit.time()
        time_sec = float(t.hour() * 3600 + t.minute() * 60 + t.second())

        self._extract_btn.setEnabled(False)
        mode = "VapourSynth" if self._vs_method else "FFmpeg"
        self._status_label.setText(f"正在提取帧（{mode}），请稍候…")
        set_status_label(self._status_label, "info")

        self._worker = _FrameWorker(
            ffmpeg=ffmpeg,
            video=self._video_path,
            time_sec=time_sec,
            tmp_dir=self._tmp_dir,
            filter_str=self._filter,
            vs_params=self._build_vs_params(),
            render_seq=self._render_seq,
        )
        self._worker.finished.connect(self._on_frames_ready)
        self._worker.error.connect(self._on_error)
        self._worker.cancelled.connect(self._on_cancelled)
        self._render_seq += 1
        self._worker.start()

    def _on_frames_ready(self, orig: str, denoised: str, _diff: str) -> None:
        self._orig_view.set_image(orig)
        self._deno_view.set_image(denoised)
        self._status_label.setText("预览已更新")
        set_status_label(self._status_label, "success")
        self._extract_btn.setEnabled(True)

    def _on_error(self, msg: str) -> None:
        self._status_label.setText(f"错误：{msg}")
        set_status_label(self._status_label, "error")
        self._extract_btn.setEnabled(True)

    def _on_cancelled(self) -> None:
        self._status_label.setText("已取消")
        set_status_label(self._status_label)
        self._extract_btn.setEnabled(True)

    def _fit_views(self) -> None:
        self._orig_view.fit()
        self._deno_view.fit()

    def _prepare_to_close(self) -> bool:
        if not stop_worker(self._worker):
            self._status_label.setText("正在取消…")
            set_status_label(self._status_label, "info")
            return False
        if not self._preview_cleanup_done:
            import shutil
            shutil.rmtree(self._tmp_dir, ignore_errors=True)
            self._preview_cleanup_done = True
        return True

    def accept(self) -> None:
        if self._prepare_to_close():
            super().accept()

    def reject(self) -> None:
        if self._prepare_to_close():
            super().reject()

    def closeEvent(self, event) -> None:
        if not self._prepare_to_close():
            event.ignore()
            return
        super().closeEvent(event)
