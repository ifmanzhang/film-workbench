"""Compact one/two-anchor editor shared by external and embedded text."""
from __future__ import annotations

import copy

from PyQt6.QtCore import QTime, pyqtSignal
from PyQt6.QtWidgets import QComboBox, QGridLayout, QLabel, QStyle, QTimeEdit, QToolButton, QWidget

from src.services.subtitle_timing import parse_timing, timing_summary
from src.ui.icons import standard_icon
from src.ui.style_roles import set_status_label


class CalibrationWidget(QWidget):
    changed = pyqtSignal()

    def __init__(self, track, inherited=None, parent=None):
        super().__init__(parent)
        self.original = copy.deepcopy(track.get("timing"))
        self.inherited = copy.deepcopy(inherited)
        self.selected_event = None
        layout = QGridLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setHorizontalSpacing(10)
        layout.setColumnStretch(1, 1)
        layout.setColumnStretch(3, 1)
        layout.addWidget(QLabel("时间校准"), 0, 0)
        self.mode = QComboBox()
        for label, value in (("沿用整体设置", "inherit"), ("单点偏移", "one"), ("双点校准", "two"), ("不校正", "off")):
            self.mode.addItem(label, value)
        if self.original is not None and "anchors" not in self.original:
            self.mode.addItem("保留现有校正", "original")
        layout.addWidget(self.mode, 0, 1, 1, 3)
        layout.addWidget(QLabel("字幕原时间"), 1, 1)
        layout.addWidget(QLabel("影片对应时间"), 1, 3)
        self.rows = []
        for i in range(2):
            label = QLabel(f"锚点 {i + 1}")
            source, target = QTimeEdit(), QTimeEdit()
            for field in (source, target):
                field.setDisplayFormat("HH:mm:ss.zzz")
                field.setProperty("role", "calibration")
                field.setTime(QTime(0, i, 0))
                field.setMinimumWidth(150)
                field.timeChanged.connect(self.refresh)
            pick = QToolButton()
            pick.setIcon(standard_icon(QStyle.StandardPixmap.SP_ArrowDown))
            pick.setFixedSize(30, 28)
            pick.setToolTip(f"用选中对白的开始时间设置锚点 {i + 1}")
            pick.setAccessibleName(f"取对白锚点 {i + 1}")
            pick.clicked.connect(lambda _, row=i: self.pick_event(row))
            for col, widget in enumerate((label, source, pick, target)):
                layout.addWidget(widget, i + 2, col)
            self.rows.append((label, source, pick, target))
        self.summary = QLabel()
        self.summary.setWordWrap(True)
        layout.addWidget(self.summary, 4, 0, 1, 4)
        self.preview = QLabel()
        self.preview.setWordWrap(True)
        layout.addWidget(self.preview, 5, 0, 1, 4)
        initial = "inherit"
        if self.original is not None:
            initial = "original"
            anchors = self.original.get("anchors")
            if anchors:
                initial = "one" if len(anchors) == 1 else "two"
                for row, anchor in zip(self.rows, anchors):
                    row[1].setTime(QTime(0, 0).addMSecs(anchor["source_ms"]))
                    row[3].setTime(QTime(0, 0).addMSecs(anchor["target_ms"]))
        self.mode.setCurrentIndex(self.mode.findData(initial))
        self.mode.currentIndexChanged.connect(self.refresh)
        self.refresh()

    def value(self):
        mode = self.mode.currentData()
        if mode == "inherit":
            return None
        if mode == "original":
            return copy.deepcopy(self.original)
        if mode == "off":
            return {}
        return {"anchors": [{"source_ms": QTime(0, 0).msecsTo(row[1].time()),
                             "target_ms": QTime(0, 0).msecsTo(row[3].time())}
                            for row in self.rows[:1 if mode == "one" else 2]]}

    def pick_event(self, row):
        if self.selected_event is not None:
            self.rows[row][1].setTime(QTime(0, 0).addMSecs(max(0, self.selected_event.start)))

    def refresh(self, *_):
        if not hasattr(self, "summary"):
            return
        mode = self.mode.currentData()
        for i, row in enumerate(self.rows):
            for widget in row:
                widget.setEnabled(mode == "two" or (i == 0 and mode == "one"))
            row[2].setEnabled(row[1].isEnabled() and self.selected_event is not None)
        self.valid = True
        try:
            value = self.value()
            timing = parse_timing(self.inherited if value is None else value)
            self.summary.setText(timing_summary(timing))
            set_status_label(self.summary, "info")
            from src.ui.dialogs.subtitle_text_dialog import format_time
            event = self.selected_event
            if event is None:
                text = "未选中对白"
            else:
                start = round(event.start * timing.ratio) + timing.offset_ms
                end = round(event.end * timing.ratio) + timing.offset_ms
                text = "校准后：" + ("零点前，不显示" if end <= 0 else f"{format_time(start)} → {format_time(end)}")
            self.preview.setText(text)
        except ValueError as exc:
            self.valid = False
            self.summary.setText(str(exc))
            set_status_label(self.summary, "error")
            self.preview.setText("校准后：参数无效")
        self.changed.emit()
