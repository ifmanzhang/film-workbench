from __future__ import annotations

from PyQt6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QFormLayout,
    QLineEdit, QDialogButtonBox,
    QFileDialog, QLabel, QSpinBox, QCheckBox, QGroupBox, QWidget, QComboBox,
    QTabWidget, QScrollArea, QToolButton, QStyle,
)

import sqlite3
from src.core.database import get_setting, set_setting, transaction
from src.ui.icons import standard_icon


class SettingsDialog(QDialog):
    def __init__(self, conn: sqlite3.Connection, parent=None) -> None:
        super().__init__(parent)
        self._conn = conn
        self.setWindowTitle("设置")
        self.setMinimumSize(620, 440)
        self.resize(760, 560)
        self._setup_ui()
        self._load()

    def _setup_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(12)
        self._tabs = QTabWidget()
        layout.addWidget(self._tabs, 1)
        pages = []
        for title in ("常规", "外部工具", "媒体信息"):
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            content = QWidget()
            page = QVBoxLayout(content)
            page.setContentsMargins(16, 16, 16, 16)
            page.setSpacing(16)
            scroll.setWidget(content)
            self._tabs.addTab(scroll, title)
            pages.append(page)

        # ── 工具路径 ──────────────────────────────────────────────────────
        tools_group = QGroupBox("外部工具路径")
        tools_layout = QFormLayout(tools_group)

        self._ffmpeg_edit = QLineEdit()
        self._mkvmerge_edit = QLineEdit()
        self._mkvpropedit_edit = QLineEdit()

        self._vspipe_edit = QLineEdit()

        for label, edit, name in [
            ("FFmpeg", self._ffmpeg_edit, "ffmpeg"),
            ("mkvmerge", self._mkvmerge_edit, "mkvmerge"),
            ("mkvpropedit", self._mkvpropedit_edit, "mkvpropedit"),
            ("vspipe (VapourSynth)", self._vspipe_edit, "vspipe"),
        ]:
            row_widget = self._make_path_row(edit, name)
            tools_layout.addRow(label + ":", row_widget)

        pages[1].addWidget(tools_group)

        # ── 输出目录 ──────────────────────────────────────────────────────
        output_group = QGroupBox("输出设置")
        output_layout = QFormLayout(output_group)

        self._output_dir_edit = QLineEdit()
        output_dir_row = self._make_dir_row(self._output_dir_edit)
        output_layout.addRow("输出目录:", output_dir_row)

        self._jellyfin_dir_edit = QLineEdit()
        jellyfin_row = self._make_dir_row(self._jellyfin_dir_edit)
        output_layout.addRow("Jellyfin 媒体目录:", jellyfin_row)

        pages[0].addWidget(output_group)

        # ── 处理设置 ──────────────────────────────────────────────────────
        proc_group = QGroupBox("处理设置")
        proc_layout = QFormLayout(proc_group)

        self._max_workers_spin = QSpinBox()
        self._max_workers_spin.setRange(1, 8)
        proc_layout.addRow("最大并发任务数:", self._max_workers_spin)

        self._use_gpu_check = QCheckBox("新预设默认使用 NVIDIA GPU（NVENC）")
        proc_layout.addRow("", self._use_gpu_check)

        self._h265_cq_spin = QSpinBox()
        self._h265_cq_spin.setRange(0, 51)
        proc_layout.addRow("H.265 NVENC 默认 CQ:", self._h265_cq_spin)

        self._x265_crf_spin = QSpinBox()
        self._x265_crf_spin.setRange(0, 51)
        proc_layout.addRow("x265（CPU）默认 CRF:", self._x265_crf_spin)

        self._av1_cq_spin = QSpinBox()
        self._av1_cq_spin.setRange(0, 63)
        proc_layout.addRow("AV1 NVENC 默认 CQ:", self._av1_cq_spin)

        pages[0].addWidget(proc_group)

        # ── TMDB 设置 ─────────────────────────────────────────────────────
        tmdb_group = QGroupBox("TMDB 剧集名匹配")
        tmdb_layout = QFormLayout(tmdb_group)

        self._tmdb_key_edit = QLineEdit()
        self._tmdb_key_edit.setPlaceholderText("在 themoviedb.org 申请免费 API Key")
        self._tmdb_key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        show_btn = QToolButton()
        show_btn.setIcon(standard_icon(QStyle.StandardPixmap.SP_FileDialogContentsView))
        show_btn.setFixedSize(32, 30)
        show_btn.setToolTip("显示或隐藏 API Key")
        show_btn.setAccessibleName("显示或隐藏 API Key")
        show_btn.setCheckable(True)
        show_btn.toggled.connect(
            lambda on: self._tmdb_key_edit.setEchoMode(
                QLineEdit.EchoMode.Normal if on else QLineEdit.EchoMode.Password
            )
        )
        key_row = QWidget()
        key_hl = QHBoxLayout(key_row)
        key_hl.setContentsMargins(0, 0, 0, 0)
        key_hl.addWidget(self._tmdb_key_edit)
        key_hl.addWidget(show_btn)
        tmdb_layout.addRow("API Key:", key_row)

        self._tmdb_lang_combo = QComboBox()
        for label, code in [
            ("简体中文 (zh-CN)", "zh-CN"),
            ("English (en-US)", "en-US"),
            ("繁體中文 (zh-TW)", "zh-TW"),
            ("日本語 (ja-JP)", "ja-JP"),
        ]:
            self._tmdb_lang_combo.addItem(label, code)
        tmdb_layout.addRow("匹配语言:", self._tmdb_lang_combo)

        pages[2].addWidget(tmdb_group)
        for page in pages:
            page.addStretch()
        for form in (tools_layout, output_layout, proc_layout, tmdb_layout):
            form.setVerticalSpacing(12)

        # ── 按钮 ──────────────────────────────────────────────────────────
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self._save)
        buttons.rejected.connect(self.reject)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("保存")
        buttons.button(QDialogButtonBox.StandardButton.Ok).setProperty("role", "primary")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        layout.addWidget(buttons)

    def _make_path_row(self, edit: QLineEdit, tool_name: str) -> QWidget:
        widget = QWidget()
        hl = QHBoxLayout(widget)
        hl.setContentsMargins(0, 0, 0, 0)
        hl.addWidget(edit)
        btn = self._browse_button("选择 " + tool_name)
        btn.clicked.connect(lambda: self._browse_file(edit, tool_name))
        hl.addWidget(btn)
        return widget

    def _make_dir_row(self, edit: QLineEdit) -> QWidget:
        widget = QWidget()
        hl = QHBoxLayout(widget)
        hl.setContentsMargins(0, 0, 0, 0)
        hl.addWidget(edit)
        btn = self._browse_button("选择目录")
        btn.clicked.connect(lambda: self._browse_dir(edit))
        hl.addWidget(btn)
        return widget

    @staticmethod
    def _browse_button(title):
        button = QToolButton()
        button.setIcon(standard_icon(QStyle.StandardPixmap.SP_DirOpenIcon))
        button.setFixedSize(32, 30)
        button.setToolTip(title)
        button.setAccessibleName(title)
        return button

    def _browse_file(self, edit: QLineEdit, tool_name: str) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, f"选择 {tool_name} 可执行文件", "",
            "可执行文件 (*.exe);;所有文件 (*)"
        )
        if path:
            edit.setText(path)

    def _browse_dir(self, edit: QLineEdit) -> None:
        path = QFileDialog.getExistingDirectory(self, "选择目录", edit.text())
        if path:
            edit.setText(path)

    def _load(self) -> None:
        g = lambda k: get_setting(self._conn, k) or ""
        self._ffmpeg_edit.setText(g("ffmpeg_path"))
        self._mkvmerge_edit.setText(g("mkvmerge_path"))
        self._mkvpropedit_edit.setText(g("mkvpropedit_path"))
        self._vspipe_edit.setText(g("vspipe_path"))
        self._output_dir_edit.setText(g("output_dir"))
        self._jellyfin_dir_edit.setText(g("jellyfin_media_dir"))
        workers = g("max_workers")
        self._max_workers_spin.setValue(int(workers) if workers.isdigit() else 2)
        self._use_gpu_check.setChecked(g("use_gpu") == "1")
        for key, control, default in (
            ("default_hevc_nvenc_cq", self._h265_cq_spin, 26),
            ("default_x265_crf", self._x265_crf_spin, 26),
            ("default_av1_nvenc_cq", self._av1_cq_spin, 28),
        ):
            raw = g(key)
            control.setValue(int(raw) if raw.isdigit() else default)
        self._tmdb_key_edit.setText(g("tmdb_api_key") or "")
        lang = g("tmdb_language") or "zh-CN"
        idx = self._tmdb_lang_combo.findData(lang)
        if idx >= 0:
            self._tmdb_lang_combo.setCurrentIndex(idx)

    def _save(self) -> None:
        pairs = [
            ("ffmpeg_path", self._ffmpeg_edit.text().strip()),
            ("mkvmerge_path", self._mkvmerge_edit.text().strip()),
            ("mkvpropedit_path", self._mkvpropedit_edit.text().strip()),
            ("vspipe_path", self._vspipe_edit.text().strip()),
            ("output_dir", self._output_dir_edit.text().strip()),
            ("jellyfin_media_dir", self._jellyfin_dir_edit.text().strip()),
            ("max_workers", str(self._max_workers_spin.value())),
            ("use_gpu", "1" if self._use_gpu_check.isChecked() else "0"),
            ("default_hevc_nvenc_cq", str(self._h265_cq_spin.value())),
            ("default_x265_crf", str(self._x265_crf_spin.value())),
            ("default_av1_nvenc_cq", str(self._av1_cq_spin.value())),
            ("tmdb_api_key", self._tmdb_key_edit.text().strip()),
            ("tmdb_language", self._tmdb_lang_combo.currentData()),
        ]
        with transaction(self._conn):
            for key, value in pairs:
                set_setting(self._conn, key, value)
        self.accept()
