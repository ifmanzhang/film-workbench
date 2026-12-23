"""Source-relative track editing with asynchronous, read-only inventory."""
from __future__ import annotations

import copy
import re

from PyQt6.QtCore import QThread, Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QAbstractItemView, QDialog, QHBoxLayout, QHeaderView, QLabel, QPushButton,
    QStyle, QTableWidget, QTableWidgetItem, QVBoxLayout, QToolButton,
)

from src.services.media_probe import probe_media
from src.services.track_plan import KINDS, resolve_tracks
from src.ui.style_roles import set_status_label
from src.ui.icons import standard_icon


class TrackInventoryWorker(QThread):
    ready = pyqtSignal(dict)
    failed = pyqtSignal(str)

    def __init__(self, path, ffprobe, params, mkvmerge, parent=None):
        super().__init__(parent)
        self.path, self.ffprobe, self.params, self.mkvmerge = path, ffprobe, copy.deepcopy(params), mkvmerge

    def run(self):
        try:
            if self.params.get("bdmv_dir") or self.params.get("iso_path"):
                from src.services.bluray_inventory import inspect_playlist
                info, _, _ = inspect_playlist(self.params, self.ffprobe, self.mkvmerge, cancel_cb=self.isInterruptionRequested)
            else:
                info = probe_media(self.path, self.ffprobe, cancel_cb=self.isInterruptionRequested)
            if not self.isInterruptionRequested():
                self.ready.emit(info)
        except Exception as exc:
            if not self.isInterruptionRequested():
                self.failed.emit(str(exc))


class TrackDialog(QDialog):
    def __init__(self, path, ffprobe, params, *, mkvmerge="mkvmerge", parent=None):
        super().__init__(parent)
        self.setWindowTitle("输出轨道")
        self.resize(960, 540)
        self.setMinimumSize(780, 400)
        self.info, self.rows, self.rules = {}, [], []
        self._initial_rules = copy.deepcopy(params.get("track_rules", []))
        self._closing = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 14, 14, 14)
        self.status = QLabel("正在读取轨道")
        layout.addWidget(self.status)
        self.table = QTableWidget(0, 8)
        self.table.setHorizontalHeaderLabels(["保留", "序号", "类型", "编码", "语言码", "名称", "默认", "强制"])
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(34)
        for column in range(8):
            self.table.horizontalHeader().setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(5, QHeaderView.ResizeMode.Stretch)
        self.table.setWordWrap(False)
        self.table.itemSelectionChanged.connect(self._update_moves)
        layout.addWidget(self.table, 1)
        footer = QHBoxLayout()
        self.up = self._button(QStyle.StandardPixmap.SP_ArrowUp, "上移轨道", lambda: self._move(-1))
        self.down = self._button(QStyle.StandardPixmap.SP_ArrowDown, "下移轨道", lambda: self._move(1))
        footer.addWidget(self.up)
        footer.addWidget(self.down)
        footer.addStretch()
        cancel = QPushButton("取消")
        cancel.clicked.connect(self.reject)
        footer.addWidget(cancel)
        self.save = QPushButton("应用轨道选择")
        self.save.setProperty("role", "primary")
        self.save.setEnabled(False)
        self.save.clicked.connect(self.accept)
        footer.addWidget(self.save)
        layout.addLayout(footer)
        self.worker = TrackInventoryWorker(path, ffprobe, params, mkvmerge, self)
        self.worker.ready.connect(self._loaded)
        self.worker.failed.connect(self._error)
        self.worker.finished.connect(self._finished)
        self.worker.start()

    def _button(self, icon, label, callback):
        button = QToolButton()
        button.setIcon(standard_icon(icon))
        button.setToolTip(label)
        button.setAccessibleName(label)
        button.setFixedSize(30, 28)
        button.clicked.connect(callback)
        button.setEnabled(False)
        return button

    def _loaded(self, info):
        if self._closing:
            return
        self.info = info
        rules = {rule["stream_index"]: rule for rule in self._initial_rules}
        try:
            resolve_tracks(info, {"track_rules": self._initial_rules})
        except ValueError as exc:
            self._error(str(exc))
            rules = {}
        self.rows = [copy.deepcopy(s) for s in info["streams"] if s.get("codec_type") in KINDS]
        self.rows.sort(key=lambda s: rules.get(s["index"], {}).get("order", s["index"]))
        for stream in self.rows:
            rule = rules.get(stream["index"], {})
            stream["selection"] = {
                "keep": rule.get("keep", True),
                "language": rule.get("language", stream.get("tags", {}).get("language", "und")),
                "track_name": rule.get("track_name", stream.get("tags", {}).get("title", "")),
                "is_default": rule.get("is_default", bool(stream.get("disposition", {}).get("default", 0))),
                "is_forced": rule.get("is_forced", bool(stream.get("disposition", {}).get("forced", 0))),
            }
        self._populate()
        if not rules and self._initial_rules:
            self.status.setText("保存的轨道布局与来源不同，已恢复原始轨道，请重新选择")
            set_status_label(self.status, "warning")
        else:
            self.status.setText(f"{len(self.rows)} 条轨道")
        self.save.setEnabled(bool(self.rows))

    def _populate(self):
        self.table.setRowCount(len(self.rows))
        types = {"video": "视频", "audio": "音频", "subtitle": "字幕", "attachment": "附件"}
        for row, stream in enumerate(self.rows):
            selection, kind = stream["selection"], stream["codec_type"]
            values = (selection["keep"], stream["index"], types[kind], stream.get("codec_name", ""),
                      selection["language"], selection["track_name"], selection["is_default"], selection["is_forced"])
            for column, value in enumerate(values):
                item = QTableWidgetItem()
                flags = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
                if column in (0, 6, 7):
                    item.setCheckState(Qt.CheckState.Checked if value else Qt.CheckState.Unchecked)
                    if (column == 0 and (kind != "video" or stream.get("disposition", {}).get("attached_pic"))) or (column in (6, 7) and kind in {"audio", "subtitle"}):
                        flags |= Qt.ItemFlag.ItemIsUserCheckable
                else:
                    item.setText(str(value))
                    item.setToolTip(str(value))
                    if column in (4, 5) and kind in {"audio", "subtitle"}:
                        flags |= Qt.ItemFlag.ItemIsEditable
                item.setFlags(flags)
                self.table.setItem(row, column, item)
        self._update_moves()

    def _collect(self):
        for row, stream in enumerate(self.rows):
            stream["selection"] = {
                "keep": self.table.item(row, 0).checkState() == Qt.CheckState.Checked,
                "language": self.table.item(row, 4).text().strip().lower() or "und",
                "track_name": self.table.item(row, 5).text().strip(),
                "is_default": self.table.item(row, 6).checkState() == Qt.CheckState.Checked,
                "is_forced": self.table.item(row, 7).checkState() == Qt.CheckState.Checked,
            }

    def _can_move(self, row, delta):
        other = row + delta
        return (0 <= row < len(self.rows) and 0 <= other < len(self.rows)
                and self.rows[row]["codec_type"] in {"audio", "subtitle"}
                and self.rows[row]["codec_type"] == self.rows[other]["codec_type"])

    def _update_moves(self):
        if hasattr(self, "up"):
            self.up.setEnabled(self._can_move(self.table.currentRow(), -1))
            self.down.setEnabled(self._can_move(self.table.currentRow(), 1))

    def _move(self, delta):
        row = self.table.currentRow()
        if self._can_move(row, delta):
            self._collect()
            self.rows[row], self.rows[row + delta] = self.rows[row + delta], self.rows[row]
            self._populate()
            self.table.selectRow(row + delta)

    def accept(self):
        if self.worker.isRunning() or not self.rows:
            return
        self._collect()
        rules = []
        for order, stream in enumerate(self.rows):
            selection = stream["selection"]
            editable = stream["codec_type"] in {"audio", "subtitle"}
            if editable and not re.fullmatch(r"[a-z]{2,3}", selection["language"]):
                self._error("语言码需为 2 或 3 个英文字母，例如 eng、chi、jpn、und")
                return
            rules.append({"stream_index": stream["index"], "codec_type": stream["codec_type"],
                          "codec_name": stream.get("codec_name"), "source_language": stream.get("tags", {}).get("language", "und"),
                          "order": order, **(selection if editable else {"keep": selection["keep"]})})
        try:
            resolve_tracks(self.info, {"track_rules": rules})
        except ValueError as exc:
            self._error(str(exc))
            return
        self.rules = rules
        super().accept()

    def _error(self, message):
        self.status.setText(message)
        self.status.setWordWrap(True)
        set_status_label(self.status, "error")

    def reject(self):
        self._closing = True
        if self.worker.isRunning():
            self.worker.requestInterruption()
            self.status.setText("正在取消读取")
        else:
            super().reject()

    def _finished(self):
        if self._closing:
            super().reject()

    def closeEvent(self, event):
        if self.worker.isRunning():
            event.ignore()
            self.reject()
        else:
            super().closeEvent(event)
