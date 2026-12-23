"""处理工作区的前后帧对比，使用当前配置快照并隔离过期渲染结果。"""
from __future__ import annotations

import sqlite3
import copy
import json
import tempfile
from pathlib import Path
from typing import Any

from PyQt6.QtCore import Qt, QTime, pyqtSignal
from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QLabel, QSplitter, QStackedWidget, QMessageBox,
)

from src.core.database import get_setting
from src.ui.render_params import build_render_params_from_process_params
from src.ui.preview_options import PreviewOptions
from src.ui.preview_assets import PreviewAssets
from src.ui.style_roles import set_hint_label, set_status_label
from src.ui.thread_lifecycle import stop_worker
from src.ui.widgets import _SyncView, ElidedLabel
from src.ui.operation_labels import OP_ZH
from src.workers.frame_worker import FrameWorker as _FrameWorker


class PreviewPanel(QWidget):
    """选中预设后嵌入主窗口右半部分的前后帧对比预览。

    使用方法：
      panel = PreviewPanel()
      panel.set_connection(conn)
      panel.set_target(media_id, operation, params, preset_name)
      panel.clear()           # 取消选中时
    """

    # 用户点了顶部"退出预览"按钮时发出，主窗口收到后切回正常视图
    exit_requested = pyqtSignal()
    clip_requested = pyqtSignal(float, int)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._conn: sqlite3.Connection | None = None
        self._media_id: int | None = None
        self._media_path: str = ""
        self._operation: str = ""
        self._params: dict[str, Any] = {}
        self._preset_name: str = ""
        self._worker: _FrameWorker | None = None
        self._tmp_dir = tempfile.mkdtemp(prefix="film_preview_panel_")
        self._assets = PreviewAssets(self._tmp_dir, self)
        self._assets.ready.connect(self._on_difference_ready)
        self._assets.error.connect(self._on_difference_error)
        self._last_proc: str = ""
        self._last_diff: str = ""
        self._render_seq = 0
        self._cleanup_done = False
        self._target_key = None
        self._stale = False

        self._setup_ui()

    # ── UI ──────────────────────────────────────────────────────────────────

    def _setup_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        self._stack = QStackedWidget(self)
        outer.addWidget(self._stack)

        # Page 0：空状态（没选中目标）
        self._empty_page = self._build_empty_page()
        self._stack.addWidget(self._empty_page)

        # Page 1：实际预览
        self._preview_page = self._build_preview_page()
        self._stack.addWidget(self._preview_page)

        self._stack.setCurrentIndex(0)

    def _build_empty_page(self) -> QWidget:
        w = QWidget()
        w.setObjectName("previewEmptyPage")
        lay = QVBoxLayout(w)
        lay.setContentsMargins(20, 20, 20, 20)
        lay.addStretch()

        title = QLabel("预览")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        title.setProperty("role", "previewTitle")
        lay.addWidget(title)

        self._empty_hint = QLabel("尚未选择配置与媒体")
        self._empty_hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        set_hint_label(self._empty_hint, size="normal")
        self._empty_hint.setWordWrap(True)
        lay.addWidget(self._empty_hint)

        lay.addStretch()
        return w

    def _build_preview_page(self) -> QWidget:
        panel = QWidget()
        panel.setObjectName("previewPanel")
        lay = QVBoxLayout(panel)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        # 顶部信息条 — 显示当前预设/操作/文件名（退出按钮已挪到右半部分顶部，常驻可见）
        self._info_bar = ElidedLabel("")
        self._info_bar.setObjectName("previewInfoBar")
        self._info_bar.setFixedHeight(32)
        lay.addWidget(self._info_bar)
        self._preview_options = PreviewOptions(panel, clips=True)
        self._preview_options.clip_requested.connect(lambda seconds: self.clip_requested.emit(
            float(self._time_edit.time().msecsSinceStartOfDay() / 1000), seconds))
        lay.addWidget(self._preview_options)

        # 视图分割
        view_splitter = QSplitter(Qt.Orientation.Vertical, panel)

        def _view_with_bar(text: str) -> tuple[QWidget, _SyncView, QLabel]:
            w = QWidget()
            w.setObjectName("previewFramePane")
            wl = QVBoxLayout(w)
            wl.setContentsMargins(0, 0, 0, 0)
            wl.setSpacing(0)
            bar = ElidedLabel(text)
            bar.setFixedHeight(24)
            bar.setProperty("role", "previewFrameBar")
            wl.addWidget(bar)
            view = _SyncView(w)
            wl.addWidget(view, stretch=1)
            return w, view, bar

        orig_w, self._orig_view, _orig_bar       = _view_with_bar("渲 染 前")
        proc_w, self._proc_view, self._proc_bar  = _view_with_bar("渲 染 后")
        self._orig_view.set_partner(self._proc_view)
        self._proc_view.set_partner(self._orig_view)
        self._orig_view.set_placeholder("尚无预览")
        self._proc_view.set_placeholder("尚无处理结果")
        view_splitter.addWidget(orig_w)
        view_splitter.addWidget(proc_w)
        lay.addWidget(view_splitter, stretch=1)

        from src.ui.preview_controls import build_preview_controls
        lay.addWidget(build_preview_controls(self, self._on_refresh, status_name="_status_lbl"))
        return panel

    # ── public API ──────────────────────────────────────────────────────────

    def set_connection(self, conn: sqlite3.Connection) -> None:
        self._conn = conn

    def clear(self, message: str = "尚未选择配置。") -> None:
        """重置到空状态（无选中预设）。"""
        self._invalidate_render()
        self._target_key = None
        self._stale = False
        self._media_id = None
        self._media_path = ""
        self._operation = ""
        self._params = {}
        self._preset_name = ""
        self._stack.setCurrentIndex(0)
        self._empty_hint.setText(message)

    def set_target(self,
                   media_id: int | None,
                   operation: str,
                   params: dict,
                   preset_name: str = "") -> None:
        """设置预览目标。media_id=None 时显示"请选中文件"提示。"""
        key = (media_id, operation, json.dumps({k: v for k, v in params.items() if k != "output_stem"},
                                               sort_keys=True, ensure_ascii=False))
        same = key == self._target_key
        retain = media_id == self._media_id and bool(self._last_proc) and self._orig_view._item is not None
        if not same:
            self._invalidate_render()
        self._target_key = key
        self._operation = operation or ""
        self._params = copy.deepcopy(params or {})
        self._preset_name = preset_name or ""

        if not media_id or self._conn is None:
            self._media_id = None
            self._media_path = ""
            self._stack.setCurrentIndex(0)
            self._empty_hint.setText(
                f"当前配置：{preset_name}\n尚未选择媒体。"
            )
            return

        row = self._conn.execute(
            "SELECT path, duration_sec FROM media_files WHERE id=?", (media_id,)
        ).fetchone()
        if not row:
            self.clear()
            return

        self._media_id = media_id
        self._media_path = row["path"]
        file_name = Path(self._media_path).name
        duration = row["duration_sec"] or 0
        if duration > 0 and self._time_edit.time().msecsSinceStartOfDay() / 1000 >= duration:
            self._time_edit.setTime(QTime(0, 0).addSecs(int(duration / 2)))
        self._preview_options.clip.setEnabled(operation not in {"set_default_tracks", "remux_bluray"})
        info_text = (
            f"{preset_name or '未命名配置'} · {OP_ZH.get(operation, operation)} · {file_name}"
        )
        self._info_bar.setText(info_text)

        if same:
            return
        if retain:
            self._mark_stale()
            self._stack.setCurrentIndex(1)
            return

        # 重置预览视图（避免显示上次的图）
        self._stale = False
        self._orig_view.set_placeholder("尚无预览")
        self._proc_view.set_placeholder("尚无处理结果")
        self._diff_btn.setChecked(False)
        self._diff_btn.setEnabled(False)
        self._last_proc = ""
        self._last_diff = ""
        self._status_lbl.setText("—")
        set_status_label(self._status_lbl, strong=True)
        self._refresh_btn.setEnabled(True)
        self._proc_bar.setText("渲 染 后")

        self._stack.setCurrentIndex(1)

    # ── render ──────────────────────────────────────────────────────────────

    def _mark_stale(self):
        self._stale = True
        self._diff_btn.setChecked(False)
        self._diff_btn.setEnabled(False)
        self._proc_view.set_image(self._last_proc, fit=False)
        self._proc_bar.setText("上次结果 · 参数已变更")
        self._status_lbl.setText("待更新")
        set_status_label(self._status_lbl, "warning", strong=True)
        self._refresh_btn.setEnabled(True)

    def _on_refresh(self) -> None:
        if self._conn is None or not self._media_path:
            return
        if self.is_rendering():
            return

        try:
            render = build_render_params_from_process_params(
                self._conn, self._operation, self._params
            )
            frame_dir = self._assets.begin()
        except Exception as e:
            QMessageBox.warning(self, "预览构造失败", f"无法从预设构造渲染参数：{e}")
            return

        ffmpeg = get_setting(self._conn, "ffmpeg_path") or "ffmpeg"
        t = self._time_edit.time()
        time_sec = float(t.hour() * 3600 + t.minute() * 60 + t.second())

        # 更新"渲染后"标题
        tags = render["tags"]
        if tags:
            self._proc_bar.setText("渲 染 后  [" + "  →  ".join(tags) + "]")
        else:
            self._proc_bar.setText("渲 染 后  [无滤镜]")

        self._refresh_btn.setEnabled(False)
        self._diff_btn.setChecked(False)
        self._diff_btn.setEnabled(False)
        self._last_proc = self._last_diff = ""
        self._status_lbl.setText("渲染中…")
        set_status_label(self._status_lbl, "info", strong=True)

        self._render_seq += 1
        render_seq = self._render_seq
        worker = _FrameWorker(
            ffmpeg=ffmpeg,
            video=self._media_path,
            time_sec=time_sec,
            tmp_dir=frame_dir,
            filter_str=render["filter_str"],
            vs_params=render["vs_params"],
            encoder_params=render["encoder_params"],
            subtitle_filter=render["subtitle_filter"],
            render_seq=render_seq,
            processing_request=render["processing_request"],
            preview_mode=self._preview_options.render_mode(),
            lazy_diff=True,
        )
        worker.finished.connect(
            lambda orig, proc, diff, seq=render_seq:
            self._on_render_done(seq, orig, proc, diff)
        )
        worker.error.connect(
            lambda msg, seq=render_seq: self._on_render_error(seq, msg)
        )
        worker.cancelled.connect(
            lambda seq=render_seq: self._on_render_cancelled(seq)
        )
        self._worker = worker
        worker.start()

    def _on_render_done(
        self, render_seq: int, orig: str, proc: str, diff: str
    ) -> None:
        if render_seq != self._render_seq:
            return
        self._last_proc = proc
        self._stale = False
        self._last_diff = diff
        self._assets.publish(orig, proc, diff)

        preserve_view = self._orig_view._item is not None and not self._orig_view._fit_mode
        if preserve_view:
            saved_t  = self._orig_view.transform()
            saved_hs = self._orig_view.horizontalScrollBar().value()
            saved_vs = self._orig_view.verticalScrollBar().value()

        self._orig_view.set_image(orig)
        self._proc_view.set_image(proc)

        if preserve_view:
            for v in (self._orig_view, self._proc_view):
                v._syncing = True
            self._orig_view.setTransform(saved_t)
            self._proc_view.setTransform(saved_t)
            self._orig_view.horizontalScrollBar().setValue(saved_hs)
            self._orig_view.verticalScrollBar().setValue(saved_vs)
            self._proc_view.horizontalScrollBar().setValue(saved_hs)
            self._proc_view.verticalScrollBar().setValue(saved_vs)
            for v in (self._orig_view, self._proc_view):
                v._syncing = False

        self._diff_btn.setChecked(False)
        self._diff_btn.setEnabled(True)

        self._status_lbl.setText("完成")
        set_status_label(self._status_lbl, "success", strong=True)
        self._refresh_btn.setEnabled(True)

    def _on_render_error(self, render_seq: int, msg: str) -> None:
        if render_seq != self._render_seq:
            return
        self._status_lbl.setText("错误")
        set_status_label(self._status_lbl, "error", strong=True)
        self._refresh_btn.setEnabled(True)
        QMessageBox.critical(self, "渲染预览失败", msg)

    def _on_render_cancelled(self, render_seq: int) -> None:
        if render_seq != self._render_seq:
            return
        self._status_lbl.setText("已取消")
        set_status_label(self._status_lbl, strong=True)
        self._refresh_btn.setEnabled(True)

    def _on_toggle_diff(self, checked: bool) -> None:
        if checked and not self._last_diff:
            self._refresh_btn.setEnabled(False)
            self._diff_btn.setEnabled(False)
            self._status_lbl.setText("计算中")
            set_status_label(self._status_lbl, "info", strong=True)
            self._assets.request_difference(get_setting(self._conn, "ffmpeg_path") or "ffmpeg")
            return
        if checked and self._last_diff and Path(self._last_diff).exists():
            self._proc_view.set_image(self._last_diff, fit=False)
            self._proc_bar.setText("渲 染 后  [差异图 ×25 — 白=有变化]")
        else:
            self._diff_btn.setChecked(False)
            if self._last_proc and Path(self._last_proc).exists():
                self._proc_view.set_image(self._last_proc, fit=False)
            self._proc_bar.setText("渲 染 后")

    def _on_difference_ready(self, path: str) -> None:
        self._last_diff = path
        self._refresh_btn.setEnabled(True)
        self._diff_btn.setEnabled(True)
        self._status_lbl.setText("完成")
        set_status_label(self._status_lbl, "success", strong=True)
        self._on_toggle_diff(self._diff_btn.isChecked())

    def _on_difference_error(self, message: str) -> None:
        self._diff_btn.setChecked(False)
        self._diff_btn.setEnabled(True)
        self._refresh_btn.setEnabled(True)
        self._status_lbl.setText("错误")
        set_status_label(self._status_lbl, "error", strong=True)
        QMessageBox.warning(self, "差异计算失败", message)

    def _invalidate_render(self) -> None:
        """Make queued callbacks stale and ask any active render to stop."""
        self._render_seq += 1
        self._assets.cancel()
        if self._worker and self._worker.isRunning():
            self._worker.cancel()

    def cancel_render(self) -> None:
        self._invalidate_render()

    def is_rendering(self) -> bool:
        return bool(self._worker and self._worker.isRunning()) or self._assets.is_running()

    def shutdown(self, timeout_ms: int = 5000) -> bool:
        """Stop rendering and release the panel's temporary files."""
        self._render_seq += 1
        if not stop_worker(self._worker, timeout_ms) or not self._assets.shutdown(timeout_ms):
            self._status_lbl.setText("正在取消…")
            set_status_label(self._status_lbl, "info", strong=True)
            return False
        if not self._cleanup_done:
            import shutil
            shutil.rmtree(self._tmp_dir, ignore_errors=True)
            self._cleanup_done = True
        return True
