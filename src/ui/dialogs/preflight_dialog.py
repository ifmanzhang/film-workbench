"""Cancellable batch review over immutable, per-file processing snapshots."""
from __future__ import annotations

import copy
from pathlib import Path

from PyQt6.QtCore import QThread, Qt, QSize, pyqtSignal
from PyQt6.QtGui import QFontDatabase
from PyQt6.QtWidgets import (
    QAbstractItemView, QCheckBox, QDialog, QHBoxLayout, QHeaderView, QLabel,
    QPlainTextEdit, QProgressBar, QPushButton, QStyle, QTableWidget, QTableWidgetItem, QVBoxLayout,
)

from src.services.preflight import inspect_batch, selection_space_ok
from src.services.subprocess_runner import CommandCancelled
from src.ui.style_roles import set_status_label


class PreflightWorker(QThread):
    completed = pyqtSignal(list)
    failed = pyqtSignal(str)
    progress = pyqtSignal(int, int)

    def __init__(self, rows, operation, params, ffprobe, options, parent=None):
        super().__init__(parent)
        self.request = (copy.deepcopy(rows), operation, copy.deepcopy(params), ffprobe)
        self.options = options

    def run(self):
        try:
            items = inspect_batch(*self.request, **self.options,
                                  cancel_cb=self.isInterruptionRequested, progress_cb=self.progress.emit)
            if not self.isInterruptionRequested():
                self.completed.emit(items)
        except CommandCancelled:
            pass
        except Exception as exc:
            if not self.isInterruptionRequested():
                self.failed.emit(str(exc))


class PreflightDialog(QDialog):
    def __init__(self, rows, operation, params, ffprobe, *, output_root="", mkvmerge="mkvmerge", parent=None):
        super().__init__(parent)
        self.setWindowTitle("提交前检查")
        self.resize(1100, 620)
        self.setMinimumSize(850, 480)
        self.items = []
        self.inspection_complete = False
        self._closing = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(10)
        self.summary = QLabel(f"正在检查 {len(rows)} 个文件")
        layout.addWidget(self.summary)
        self.progress = QProgressBar()
        self.progress.setRange(0, len(rows))
        layout.addWidget(self.progress)
        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["选择", "来源", "处理变化", "输出文件", "状态"])
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setWordWrap(False)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(38)
        header = self.table.horizontalHeader()
        for column in (0, 4):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        for column in (1, 2, 3):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.Stretch)
        self.table.itemChanged.connect(self._selection_changed)
        self.table.itemSelectionChanged.connect(self._show_detail)
        layout.addWidget(self.table, 1)
        self.detail = QPlainTextEdit()
        self.detail.setReadOnly(True)
        self.detail.setMaximumHeight(138)
        layout.addWidget(self.detail)
        self.confirm = QCheckBox("已确认所选文件的提示")
        self.confirm.hide()
        self.confirm.toggled.connect(self._selection_changed)
        layout.addWidget(self.confirm)
        footer = QHBoxLayout()
        self.space = QLabel("")
        footer.addWidget(self.space, 1)
        cancel = QPushButton("取消")
        cancel.clicked.connect(self.reject)
        footer.addWidget(cancel)
        self.submit = QPushButton("加入队列")
        self.submit.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_MediaPlay))
        self.submit.setProperty("role", "primary")
        self.submit.setEnabled(False)
        self.submit.clicked.connect(self.accept)
        footer.addWidget(self.submit)
        layout.addLayout(footer)
        self.worker = PreflightWorker(rows, operation, params, ffprobe, {
            "output_root": output_root, "mkvmerge": mkvmerge, "fonts": tuple(QFontDatabase.families()),
        }, self)
        self.worker.progress.connect(lambda current, total: self.progress.setValue(current))
        self.worker.completed.connect(self._completed)
        self.worker.failed.connect(self._failed)
        self.worker.finished.connect(self._finished)
        self.worker.start()

    def _completed(self, items):
        if self._closing:
            return
        self.items = items
        self.inspection_complete = True
        self.progress.hide()
        self.table.blockSignals(True)
        self.table.setRowCount(len(items))
        for row, item in enumerate(items):
            check = QTableWidgetItem()
            check.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsUserCheckable)
            check.setCheckState(Qt.CheckState.Unchecked if item.errors else Qt.CheckState.Checked)
            if item.errors:
                check.setFlags(Qt.ItemFlag.NoItemFlags)
            self.table.setItem(row, 0, check)
            status = "需处理" if item.errors else "需确认" if item.warnings else "就绪"
            for column, value in enumerate((Path(item.source).name, " · ".join(item.changes), Path(item.destination).name, status), 1):
                cell = QTableWidgetItem(value)
                cell.setToolTip(item.destination if column == 3 else value)
                if column == 4:
                    cell.setText("")
                    cell.setSizeHint(QSize(64, 38))
                self.table.setItem(row, column, cell)
            label = QLabel(status)
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            set_status_label(label, "error" if item.errors else "warning" if item.warnings else "success")
            self.table.setCellWidget(row, 4, label)
        self.table.blockSignals(False)
        ready = sum(not item.errors for item in items)
        self.summary.setText(f"{len(items)} 个文件 · {ready} 个可提交 · {len(items) - ready} 个需处理")
        self._selection_changed()
        if items:
            self.table.selectRow(0)

    def selected_items(self):
        return [item for row, item in enumerate(self.items)
                if not item.errors and self.table.item(row, 0).checkState() == Qt.CheckState.Checked]

    def _selection_changed(self, *_args):
        if _args and isinstance(_args[0], QTableWidgetItem):
            self.confirm.blockSignals(True)
            self.confirm.setChecked(False)
            self.confirm.blockSignals(False)
        selected = self.selected_items()
        warning = any(item.warnings for item in selected)
        self.confirm.setVisible(warning)
        space_ok = selection_space_ok(selected)
        reserved = sum(item.estimated_bytes for item in selected) / 1024**3
        self.space.setText(f"工作空间预留 {reserved:.2f} GB" if space_ok else "所选文件的累计空间预留超过可用空间")
        set_status_label(self.space, "info" if space_ok else "error")
        self.submit.setText(f"加入队列（{len(selected)}）")
        self.submit.setEnabled(bool(selected) and space_ok and (not warning or self.confirm.isChecked()))

    def _show_detail(self):
        row = self.table.currentRow()
        if not 0 <= row < len(self.items):
            return
        item = self.items[row]
        self.detail.setPlainText("\n".join([
            f"来源：{item.source}", f"输出：{item.destination}", *item.changes,
            *("需处理：" + text for text in item.errors), *("提示：" + text for text in item.warnings),
        ]))

    def _failed(self, message):
        self.inspection_complete = True
        self.progress.hide()
        self.summary.setText("预检查未完成")
        set_status_label(self.summary, "error")
        self.detail.setPlainText(message)

    def accept(self):
        if not self.worker.isRunning() and self.submit.isEnabled():
            super().accept()

    def reject(self):
        self._closing = True
        if self.worker.isRunning():
            self.worker.requestInterruption()
            self.summary.setText("正在取消检查")
            self.submit.setEnabled(False)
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
