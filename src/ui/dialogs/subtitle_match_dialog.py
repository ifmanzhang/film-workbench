"""Per-file subtitle review; a single background scan and explicit overrides."""
from __future__ import annotations

import copy
from pathlib import Path

from PyQt6.QtCore import QThread, Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QAbstractItemView, QDialog, QFileDialog, QHBoxLayout, QHeaderView, QLabel,
    QPushButton, QSplitter, QStyle, QTableWidget, QTableWidgetItem, QToolButton, QVBoxLayout, QWidget,
)

from src.services.subtitle_matching import SubtitleIndex, source_key, track_params
from src.ui.icons import standard_icon
from src.ui.style_roles import set_status_label


class SubtitleMatchWorker(QThread):
    ready = pyqtSignal(list)
    failed = pyqtSignal(str)

    def __init__(self, paths, folder, parent):
        super().__init__(parent)
        self.paths, self.folder = paths, folder

    def run(self):
        try:
            from src.services.subtitle_finder import SUBTITLE_EXTS, _SUB_DIRS
            if self.folder:
                index = SubtitleIndex.from_folder(self.folder, cancel_cb=self.isInterruptionRequested)
            else:
                files = []
                for directory in {Path(p).parent for p in self.paths}:
                    for child in [directory] + [directory / d for d in _SUB_DIRS]:
                        if self.isInterruptionRequested():
                            return
                        if child.is_dir():
                            files.extend(f for f in child.iterdir() if f.suffix.lower() in SUBTITLE_EXTS and f.is_file())
                index = SubtitleIndex(files)
            results = []
            for path in self.paths:
                if self.isInterruptionRequested():
                    return
                results.append(index.candidates(path))
            self.ready.emit(results)
        except Exception as exc:
            if not self.isInterruptionRequested():
                self.failed.emit(str(exc))


class SubtitleMatchDialog(QDialog):
    def __init__(self, paths, folder, overrides=None, *, parent=None, inherited_timing=None):
        super().__init__(parent)
        self.inherited_timing = copy.deepcopy(inherited_timing)
        self.setWindowTitle("逐集字幕确认")
        self.resize(1080, 580)
        self.setMinimumSize(840, 420)
        self.paths = list(dict.fromkeys(paths))
        self.overrides = {source_key(p): copy.deepcopy(t) for p, t in (overrides or {}).items()}
        self.candidates, self.choices, self.confirmed = [], [], []
        self._closing = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 14, 14, 14)
        self.status = QLabel("正在扫描字幕")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        splitter = QSplitter()
        self.media = QTableWidget(0, 2)
        self.media.setHorizontalHeaderLabels(["媒体文件", "状态"])
        self.media.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.media.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.media.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.media.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.media.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.media.verticalHeader().hide()
        self.media.setWordWrap(False)
        self.media.currentCellChanged.connect(self._select_media)
        splitter.addWidget(self.media)
        right = QWidget()
        detail = QVBoxLayout(right)
        detail.setContentsMargins(10, 0, 0, 0)
        self.candidate_status = QLabel()
        detail.addWidget(self.candidate_status)
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["选择", "字幕文件", "语言", "匹配依据"])
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(34)
        self.table.setWordWrap(False)
        for column in (0, 2, 3):
            self.table.horizontalHeader().setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.table.itemChanged.connect(self._changed)
        detail.addWidget(self.table, 1)
        self.actions = QHBoxLayout()
        self.add = QToolButton()
        self.add.setIcon(standard_icon(QStyle.StandardPixmap.SP_DialogOpenButton))
        self.add.setToolTip("添加本集字幕")
        self.add.setAccessibleName("添加本集字幕")
        self.add.setFixedSize(32, 30)
        self.add.clicked.connect(self._browse)
        self.actions.addWidget(self.add)
        self.text_button = QToolButton()
        self.text_button.setIcon(standard_icon(QStyle.StandardPixmap.SP_FileDialogContentsView))
        self.text_button.setToolTip("字幕文本与字符编码")
        self.text_button.setAccessibleName("字幕文本")
        self.text_button.setFixedSize(32, 30)
        self.text_button.setEnabled(False)
        self.text_button.clicked.connect(self._edit_text)
        self.table.currentCellChanged.connect(lambda row, *_: self.text_button.setEnabled(row >= 0))
        self.table.cellDoubleClicked.connect(lambda *_: self._edit_text())
        self.actions.addWidget(self.text_button)
        self.actions.addStretch()
        self.confirm = QPushButton("确认本集选择")
        self.confirm.clicked.connect(self._confirm_current)
        self.actions.addWidget(self.confirm)
        detail.addLayout(self.actions)
        splitter.addWidget(right)
        splitter.setSizes([330, 700])
        layout.addWidget(splitter, 1)
        footer = QHBoxLayout()
        footer.addStretch()
        cancel = QPushButton("取消")
        cancel.clicked.connect(self.reject)
        footer.addWidget(cancel)
        self.save = QPushButton("应用匹配")
        self.save.setProperty("role", "primary")
        self.save.setEnabled(False)
        self.save.clicked.connect(self.accept)
        footer.addWidget(self.save)
        layout.addLayout(footer)
        self.add.setEnabled(False)
        self.confirm.setEnabled(False)
        self.worker = SubtitleMatchWorker(self.paths, folder, self)
        self.worker.ready.connect(self._loaded)
        self.worker.failed.connect(self._error)
        self.worker.finished.connect(self._finished)
        self.worker.start()

    def _loaded(self, candidates):
        if self._closing:
            return
        self.candidates = candidates
        for path, matches in zip(self.paths, candidates):
            saved = self.overrides.get(source_key(path))
            safe = [track_params(t) for t in matches if t["safe"]]
            ambiguous = any(t["reason"] == "同语言有多个版本，需确认" for t in matches)
            self.choices.append(copy.deepcopy(saved if saved is not None else safe))
            self.confirmed.append(saved is not None or bool(safe) and not ambiguous)
        self.media.setRowCount(len(self.paths))
        for row, path in enumerate(self.paths):
            item = QTableWidgetItem(Path(path).name)
            item.setToolTip(path)
            self.media.setItem(row, 0, item)
        self._update_status()
        self.add.setEnabled(bool(self.paths))
        self.confirm.setEnabled(bool(self.paths))
        self.media.setCurrentCell(0, 0)

    def _select_media(self, row, *_):
        if not 0 <= row < len(self.candidates):
            return
        options = {t["path"]: t for t in self.candidates[row]}
        for track in self.choices[row]:
            options.setdefault(track["path"], {**track, "safe": False, "reason": "手动选择"})
        selected = {t["path"] for t in self.choices[row]}
        self.candidate_status.setText(f"候选 {len(options)} · 已选 {len(selected)}" if options else "未找到自动候选")
        set_status_label(self.candidate_status, "info" if options else "warning")
        self.table.blockSignals(True)
        self.table.setRowCount(len(options))
        for index, track in enumerate(options.values()):
            for column, value in enumerate(("", Path(track["path"]).name, track.get("language", "und"), track["reason"])):
                cell = QTableWidgetItem(value)
                cell.setToolTip(track["path"] if column == 1 else value)
                if column == 0:
                    cell.setFlags(cell.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                    cell.setCheckState(Qt.CheckState.Checked if track["path"] in selected else Qt.CheckState.Unchecked)
                    cell.setData(Qt.ItemDataRole.UserRole, track_params(track))
                self.table.setItem(index, column, cell)
        self.table.blockSignals(False)

    def _changed(self, *_):
        row = self.media.currentRow()
        if row < 0:
            return
        previous = {t["path"]: t for t in self.choices[row]}
        self.choices[row] = []
        for index in range(self.table.rowCount()):
            cell = self.table.item(index, 0)
            track = cell.data(Qt.ItemDataRole.UserRole)
            if cell.checkState() == Qt.CheckState.Checked:
                self.choices[row].append(previous.get(track["path"], track))
        self.confirmed[row] = False
        self.candidate_status.setText(f"候选 {self.table.rowCount()} · 已选 {len(self.choices[row])}")
        self._update_status()

    def _confirm_current(self):
        row = self.media.currentRow()
        if row >= 0:
            self.confirmed[row] = True
            self._update_status()

    def add_paths(self, paths):
        row = self.media.currentRow()
        if row < 0:
            return
        existing = {source_key(t["path"]) for t in self.choices[row]}
        for path in paths:
            if source_key(path) not in existing:
                self.choices[row].append({"path": path, "track_name": Path(path).stem, "language": "und"})
                existing.add(source_key(path))
        self.confirmed[row] = False
        self._select_media(row)
        self._update_status()

    def _browse(self):
        paths, _ = QFileDialog.getOpenFileNames(self, "添加本集字幕", "", "字幕 (*.srt *.ass *.ssa *.vtt *.idx *.sub)")
        self.add_paths(paths)

    def _edit_text(self):
        from src.ui.dialogs.subtitle_text_dialog import SubtitleTextDialog
        row, index = self.media.currentRow(), self.table.currentRow()
        if row < 0 or index < 0:
            return
        candidate = self.table.item(index, 0).data(Qt.ItemDataRole.UserRole)
        track = next((t for t in self.choices[row] if t["path"] == candidate["path"]), candidate)
        dialog = SubtitleTextDialog(track, parent=self, inherited_timing=self.inherited_timing)
        if dialog.exec() != dialog.DialogCode.Accepted:
            return
        for group in (self.candidates[row], self.choices[row]):
            for value in group:
                if value["path"] == track["path"]:
                    value.pop("timing", None)
                    value.pop("calibration_fingerprint", None)
                    value.update(dialog.track)
        self.confirmed[row] = False
        self._select_media(row)
        self._update_status()

    def _update_status(self):
        for row, confirmed in enumerate(self.confirmed):
            label = f"已确认 {len(self.choices[row])} 轨" if confirmed else "待确认"
            self.media.setItem(row, 1, QTableWidgetItem(label))
        ready = sum(self.confirmed)
        self.status.setText(f"已确认 {ready}/{len(self.paths)} 集")
        set_status_label(self.status, "success" if ready == len(self.paths) else "warning")
        self.save.setEnabled(bool(self.paths) and all(self.confirmed))

    def accept(self):
        if not self.save.isEnabled():
            return
        for path, tracks in zip(self.paths, self.choices):
            self.overrides[source_key(path)] = copy.deepcopy(tracks)
        super().accept()

    def _error(self, message):
        self.status.setText(message)
        set_status_label(self.status, "error")

    def reject(self):
        if self.worker.isRunning():
            self._closing = True
            self.worker.requestInterruption()
            self.hide()
            return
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
