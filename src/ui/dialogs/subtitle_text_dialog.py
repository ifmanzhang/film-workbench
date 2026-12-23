"""Non-destructive subtitle text inspection with asynchronous decoding."""
from __future__ import annotations

import copy
import subprocess
import tempfile
from pathlib import Path

from PyQt6.QtCore import QAbstractTableModel, QModelIndex, QSortFilterProxyModel, QThread, Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QAbstractItemView, QComboBox, QDialog, QHBoxLayout, QHeaderView, QLabel,
    QLineEdit, QPushButton, QTableView, QVBoxLayout,
)

from src.services.subtitle_text import ENCODINGS, load_subtitle
from src.ui.style_roles import set_status_label


def format_time(milliseconds):
    value = max(0, milliseconds)
    return f"{value // 3600000:02}:{value // 60000 % 60:02}:{value // 1000 % 60:02}.{value % 1000:03}"


class CueModel(QAbstractTableModel):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.events = []

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.events)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else 3

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if index.isValid() and role in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.ToolTipRole):
            event = self.events[index.row()]
            text = event.plaintext
            if role == Qt.ItemDataRole.DisplayRole:
                text = " / ".join(text.splitlines())
            return (format_time(event.start), format_time(event.end), text)[index.column()]

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if role == Qt.ItemDataRole.DisplayRole and orientation == Qt.Orientation.Horizontal:
            return ("开始", "结束", "对白")[section]

    def replace(self, events):
        self.beginResetModel()
        self.events = list(events)
        self.endResetModel()


class SubtitleTextWorker(QThread):
    ready = pyqtSignal(object)
    failed = pyqtSignal(str)

    def __init__(self, path, encoding, parent, *, embedded=None, ffmpeg=None):
        super().__init__(parent)
        self.path, self.encoding = path, encoding
        self.embedded, self.ffmpeg = embedded, ffmpeg
        self.signature = None

    def run(self):
        try:
            from src.services.file_fingerprint import fingerprint, ensure_input_unchanged
            self.signature = fingerprint(self.path)
            if self.embedded is None:
                document = load_subtitle(self.path, self.encoding)
            else:
                from src.services.embedded_subtitles import TEXT_CODECS, extraction_command
                from src.services.subprocess_runner import run_command
                with tempfile.TemporaryDirectory(prefix="film_subtitle_text_") as directory:
                    path = Path(directory) / ("stream" + TEXT_CODECS[self.embedded["codec_name"]])
                    result = run_command(extraction_command(self.ffmpeg, self.path, self.embedded["stream_index"], path),
                                         timeout=300, cancel_cb=self.isInterruptionRequested,
                                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                    if result.returncode:
                        raise ValueError("内嵌字幕提取失败，请检查源文件与工具设置")
                    document = load_subtitle(str(path), "utf-8")
            ensure_input_unchanged(self.path, *self.signature)
            if not self.isInterruptionRequested():
                self.ready.emit(document)
        except Exception as exc:
            if not self.isInterruptionRequested():
                self.failed.emit(str(exc))


class SubtitleTextDialog(QDialog):
    def __init__(self, track, *, parent=None, inherited_timing=None, embedded=None, ffmpeg=None):
        super().__init__(parent)
        self.track = copy.deepcopy(track)
        self.embedded, self.ffmpeg = embedded, ffmpeg
        self.document = None
        self.worker = None
        self._closing = False
        self.setWindowTitle("字幕文本与校准")
        self.resize(900, 640)
        self.setMinimumSize(680, 540)
        self.layout_main = QVBoxLayout(self)
        self.layout_main.setContentsMargins(14, 14, 14, 14)
        self.source_label = QLabel(Path(track["path"]).name)
        if embedded is not None:
            self.source_label.setText(f"{Path(track['path']).name} · 内嵌字幕 #{embedded['stream_index']} · {embedded['codec_name']}")
        self.source_label.setWordWrap(True)
        self.source_label.setToolTip(track["path"])
        self.layout_main.addWidget(self.source_label)
        top = QHBoxLayout()
        top.addWidget(QLabel("字符编码"))
        self.encoding = QComboBox()
        for value in ENCODINGS:
            self.encoding.addItem("自动识别" if value == "auto" else value.upper(), value)
        self.encoding.setCurrentIndex(self.encoding.findData(track.get("encoding", "auto")))
        top.addWidget(self.encoding)
        self.search = QLineEdit()
        self.search.setPlaceholderText("搜索对白")
        self.search.setClearButtonEnabled(True)
        top.addWidget(self.search, 1)
        self.layout_main.addLayout(top)
        self.status = QLabel()
        self.status.setWordWrap(True)
        self.layout_main.addWidget(self.status)
        self.model = CueModel(self)
        self.proxy = QSortFilterProxyModel(self)
        self.proxy.setSourceModel(self.model)
        self.proxy.setFilterKeyColumn(2)
        self.proxy.setFilterCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        self.search.textChanged.connect(self.proxy.setFilterFixedString)
        self.table = QTableView()
        self.table.setModel(self.proxy)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(32)
        self.table.setWordWrap(False)
        for column in (0, 1):
            self.table.setColumnWidth(column, 138)
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.layout_main.addWidget(self.table, 1)
        from src.ui.dialogs.subtitle_calibration import CalibrationWidget
        self.calibration = CalibrationWidget(track, inherited_timing, self)
        self.layout_main.addWidget(self.calibration)
        self.table.selectionModel().currentRowChanged.connect(self._select_cue)
        self.footer = QHBoxLayout()
        self.footer.addStretch()
        cancel = QPushButton("取消")
        cancel.clicked.connect(self.reject)
        self.footer.addWidget(cancel)
        self.save = QPushButton("应用字幕设置")
        self.save.setProperty("role", "primary")
        self.save.clicked.connect(self.accept)
        self.footer.addWidget(self.save)
        self.layout_main.addLayout(self.footer)
        self.encoding.currentIndexChanged.connect(self._load)
        self.calibration.changed.connect(self._update_save)
        self._load()

    def _load(self, *_):
        if self.worker and self.worker.isRunning():
            return
        if self.worker:
            self.worker.deleteLater()
        self.document = None
        self.model.replace([])
        self.save.setEnabled(False)
        self.encoding.setEnabled(False)
        self.status.setText("正在读取字幕")
        set_status_label(self.status, "info")
        self.calibration.selected_event = None
        self.calibration.refresh()
        self.worker = SubtitleTextWorker(self.track["path"], self.encoding.currentData(), self,
                                         embedded=self.embedded, ffmpeg=self.ffmpeg)
        self.worker.ready.connect(self._loaded)
        self.worker.failed.connect(self._error)
        self.worker.finished.connect(self._finished)
        self.worker.start()

    def _loaded(self, document):
        if self._closing:
            return
        self.document = document
        self.model.replace(document.subtitles.events)
        self.status.setText(f"{document.encoding.upper()} · {len(self.model.events)} 条对白")
        set_status_label(self.status, "success")
        self._update_save()
        self.table.selectRow(0)

    def _error(self, message):
        self.status.setText(message)
        set_status_label(self.status, "error")

    def accept(self):
        if not self.save.isEnabled() or self.document is None or self.worker.isRunning():
            return
        from src.services.file_fingerprint import ensure_input_unchanged
        try:
            ensure_input_unchanged(self.track["path"], *self.worker.signature)
        except Exception as exc:
            self._error(str(exc))
            self.save.setEnabled(False)
            return
        self.track["encoding"] = self.document.encoding
        timing = self.calibration.value()
        if timing is None:
            self.track.pop("timing", None)
            self.track.pop("calibration_fingerprint", None)
        else:
            self.track["timing"] = timing
            self.track["calibration_fingerprint"] = self.worker.signature
        if self.embedded is not None:
            self.track["source_fingerprint"] = self.worker.signature
        super().accept()

    def _select_cue(self, index, _previous):
        source = self.proxy.mapToSource(index)
        self.calibration.selected_event = self.model.events[source.row()] if source.isValid() else None
        self.calibration.refresh()

    def _update_save(self):
        self.save.setEnabled(self.document is not None and self.calibration.valid)

    def reject(self):
        if self.worker and self.worker.isRunning():
            self._closing = True
            self.worker.requestInterruption()
            self.hide()
            return
        super().reject()

    def _finished(self):
        self.encoding.setEnabled(self.embedded is None)
        if self._closing:
            super().reject()

    def closeEvent(self, event):
        if self.worker and self.worker.isRunning():
            event.ignore()
            self.reject()
        else:
            super().closeEvent(event)
