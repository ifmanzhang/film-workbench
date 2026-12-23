"""Choose and calibrate source-bound MKV text subtitle streams."""
from __future__ import annotations

import copy
from pathlib import Path

from PyQt6.QtWidgets import (QAbstractItemView, QDialog, QHBoxLayout, QHeaderView, QLabel,
                            QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout)

from src.services.embedded_subtitles import TEXT_CODECS, adjustments_for
from src.services.media_probe import ffprobe_for
from src.services.subtitle_timing import parse_timing, timing_summary
from src.ui.dialogs.track_dialog import TrackInventoryWorker
from src.ui.dialogs.subtitle_text_dialog import SubtitleTextDialog
from src.ui.style_roles import set_status_label


class EmbeddedSubtitleDialog(QDialog):
    def __init__(self, path, ffmpeg, params, parent=None):
        super().__init__(parent)
        self.path, self.ffmpeg = path, ffmpeg
        self.params = copy.deepcopy(params)
        self.records = copy.deepcopy(adjustments_for(params, path))
        self.streams, self.info = [], {}
        self._closing = False
        self.setWindowTitle("内嵌文本字幕校准")
        self.resize(860, 480)
        layout = QVBoxLayout(self)
        name = QLabel(Path(path).name)
        name.setWordWrap(True)
        layout.addWidget(name)
        self.status = QLabel("正在读取字幕轨道")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["序号", "编码", "语言", "名称", "校准"])
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(34)
        for col in range(5):
            self.table.horizontalHeader().setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.table.itemSelectionChanged.connect(self._selection)
        self.table.cellDoubleClicked.connect(lambda *_: self._edit())
        layout.addWidget(self.table, 1)
        row = QHBoxLayout()
        self.edit = QPushButton("校准选中轨道…")
        self.edit.setEnabled(False)
        self.edit.clicked.connect(self._edit)
        row.addWidget(self.edit)
        self.reset = QPushButton("清除此轨校准")
        self.reset.setEnabled(False)
        self.reset.clicked.connect(self._reset)
        row.addWidget(self.reset)
        row.addStretch()
        cancel = QPushButton("取消")
        cancel.clicked.connect(self.reject)
        row.addWidget(cancel)
        self.save = QPushButton("应用校准")
        self.save.setProperty("role", "primary")
        self.save.setEnabled(False)
        self.save.clicked.connect(self.accept)
        row.addWidget(self.save)
        layout.addLayout(row)
        self.worker = TrackInventoryWorker(path, ffprobe_for(ffmpeg), {}, "mkvmerge", self)
        self.worker.ready.connect(self._loaded)
        self.worker.failed.connect(self._error)
        self.worker.finished.connect(self._finished)
        self.worker.start()

    def _loaded(self, info):
        if self._closing:
            return
        self.info = info
        self.streams = [s for s in info["streams"] if s.get("codec_type") == "subtitle"]
        self.table.setRowCount(len(self.streams))
        self._populate()
        count = sum(s.get("codec_name") in TEXT_CODECS for s in self.streams)
        self.status.setText(f"文本字幕 {count} 轨 · 图像字幕不可校准" if count else "没有可校准的内嵌文本字幕")
        set_status_label(self.status, "info" if count else "warning")
        self.save.setEnabled(True)
        self.table.selectRow(0)

    def _populate(self):
        records = {r["stream_index"]: r for r in self.records}
        for row, stream in enumerate(self.streams):
            record = records.get(stream["index"])
            text = timing_summary(parse_timing(record["timing"])) if record else "原始时间"
            if stream.get("codec_name") not in TEXT_CODECS:
                text = "图像字幕，不支持"
            values = (stream["index"], stream.get("codec_name", ""), stream.get("tags", {}).get("language", "und"),
                      stream.get("tags", {}).get("title", ""), text)
            for col, value in enumerate(values):
                item = QTableWidgetItem(str(value))
                item.setToolTip(str(value))
                self.table.setItem(row, col, item)
        self._selection()

    def _selection(self):
        row = self.table.currentRow()
        stream = self.streams[row] if 0 <= row < len(self.streams) else {}
        self.edit.setEnabled(stream.get("codec_name") in TEXT_CODECS)
        self.reset.setEnabled(any(r["stream_index"] == stream.get("index") for r in self.records))

    def _edit(self):
        if not self.edit.isEnabled():
            return
        stream = self.streams[self.table.currentRow()]
        existing = next((r for r in self.records if r["stream_index"] == stream["index"]), {})
        record = {**existing, "stream_index": stream["index"], "codec_name": stream["codec_name"]}
        dialog = SubtitleTextDialog({**record, "path": self.path, "encoding": "utf-8"},
                                    embedded=record, ffmpeg=self.ffmpeg, parent=self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.records = [r for r in self.records if r["stream_index"] != stream["index"]]
            if dialog.track.get("timing"):
                self.records.append({key: dialog.track[key] for key in ("stream_index", "codec_name", "timing", "source_fingerprint")})
            self._populate()

    def _reset(self):
        index = self.streams[self.table.currentRow()]["index"]
        self.records = [r for r in self.records if r["stream_index"] != index]
        self._populate()

    def accept(self):
        if not self.save.isEnabled() or self.worker.isRunning():
            return
        try:
            adjustments_for({**self.params, "embedded_subtitle_timing": {self.path: self.records}}, self.path, self.info)
        except Exception as exc:
            self._error(str(exc))
            return
        super().accept()

    def _error(self, message):
        self.status.setText(message)
        set_status_label(self.status, "error")

    def reject(self):
        if self.worker.isRunning():
            self._closing = True
            self.worker.requestInterruption()
            self.hide()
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
