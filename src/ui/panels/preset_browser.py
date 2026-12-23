"""预设浏览器面板（左下）。

模仿 Adobe Media Encoder 的「预设浏览器」：
- 顶部一行操作：+ 新建、− 删除、✎ 编辑、☑ 应用
- 中间表格：预设名（完整更新时间放在悬浮提示中）
- 双击行 = 选中为当前预设
- 支持向上层（MainWindow）发出选择信号
"""
from __future__ import annotations

import sqlite3
from typing import Optional

from PyQt6.QtCore import Qt, pyqtSignal, QAbstractTableModel, QModelIndex
from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QTableView,
    QPushButton, QAbstractItemView, QHeaderView, QMessageBox,
    QSizePolicy, QToolButton, QStyle,
)

from src.core.database import get_presets, delete_preset, transaction
from src.ui.icons import standard_icon


_COLS = ["预设名"]


class _PresetModel(QAbstractTableModel):
    def __init__(self) -> None:
        super().__init__()
        self._rows: list[dict] = []

    def load(self, rows: list[sqlite3.Row]) -> None:
        self.beginResetModel()
        self._rows = [dict(r) for r in rows]
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()) -> int:
        return len(self._rows)

    def columnCount(self, parent=QModelIndex()) -> int:
        return len(_COLS)

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if role == Qt.ItemDataRole.DisplayRole and orientation == Qt.Orientation.Horizontal:
            return _COLS[section]
        return None

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        row = self._rows[index.row()]
        if role == Qt.ItemDataRole.DisplayRole:
            return row.get("name", "")
        if role == Qt.ItemDataRole.ToolTipRole:
            name = row.get("name", "")
            updated_at = row.get("updated_at")
            return f"{name}\n更新于 {updated_at}" if updated_at else name
        if role == Qt.ItemDataRole.UserRole:
            return row.get("id")
        return None

    def preset_at(self, row: int) -> Optional[dict]:
        if 0 <= row < len(self._rows):
            return self._rows[row]
        return None


class PresetBrowser(QWidget):
    """左下角的预设浏览器面板。"""

    # 用户双击或单击「应用」时发出，传当前选中的 preset_id
    preset_activated = pyqtSignal(int)
    # 选中条目变化（单选）时发出，传 preset_id 或 None
    preset_selected = pyqtSignal(object)
    # 用户点击「+」/「✎」时发出，传 (preset_id_or_None, "new" | "edit")
    manage_requested = pyqtSignal(object, str)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._conn: sqlite3.Connection | None = None
        self._current_preset_id: int | None = None
        self.before_delete = lambda _preset_id: True
        self._setup_ui()

    def _setup_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(3)

        # 顶部工具条 — 4 个按钮等分撑满预设浏览器宽度，高度固定
        bar = QHBoxLayout()
        bar.setSpacing(2)
        bar.setContentsMargins(0, 0, 0, 0)
        for icon, slot, tip in (
            (QStyle.StandardPixmap.SP_FileIcon, self._on_add, "新建配置"),
            (QStyle.StandardPixmap.SP_TrashIcon, self._on_delete, "删除选中的预设"),
        ):
            b = QToolButton()
            b.setIcon(standard_icon(icon))
            b.setFixedSize(32, 30)
            b.setToolTip(tip)
            b.setAccessibleName(tip)
            b.clicked.connect(slot)
            bar.addWidget(b)
        bar.addStretch()
        layout.addLayout(bar)

        # 名称是窄面板中唯一需要扫读的信息；时间放在 tooltip。
        self._model = _PresetModel()
        self._table = QTableView()
        self._table.setModel(self._model)
        self._table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self._table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._table.setAlternatingRowColors(True)
        self._table.setTextElideMode(Qt.TextElideMode.ElideRight)
        self._table.verticalHeader().setVisible(False)
        hdr = self._table.horizontalHeader()
        hdr.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self._table.doubleClicked.connect(self._on_double_click)
        self._table.selectionModel().selectionChanged.connect(self._on_selection_changed)
        layout.addWidget(self._table)

    # ── public ────────────────────────────────────────────────────────────

    def set_connection(self, conn: sqlite3.Connection) -> None:
        self._conn = conn
        self.refresh()

    def refresh(self) -> None:
        if self._conn is None:
            return
        rows = get_presets(self._conn, None)
        self._model.load(rows)
        # 恢复之前选中
        if self._current_preset_id is not None:
            self._highlight_preset(self._current_preset_id)

    def current_preset_id(self) -> int | None:
        return self._current_preset_id

    def current_preset_name(self) -> str:
        if self._current_preset_id is None:
            return ""
        for i in range(self._model.rowCount()):
            row = self._model.preset_at(i)
            if row and row.get("id") == self._current_preset_id:
                return row.get("name", "")
        return ""

    def set_current_preset(self, preset_id: int | None) -> None:
        self._current_preset_id = preset_id
        if preset_id is not None:
            self._highlight_preset(preset_id)
        else:
            self._table.clearSelection()
            self._table.setCurrentIndex(QModelIndex())

    # ── internal ─────────────────────────────────────────────────────────

    def _highlight_preset(self, preset_id: int) -> None:
        for i in range(self._model.rowCount()):
            row = self._model.preset_at(i)
            if row and row.get("id") == preset_id:
                self._table.selectRow(i)
                return

    def _selected_preset(self) -> Optional[dict]:
        selected = self._table.selectionModel().selectedRows()
        if not selected:
            return None
        return self._model.preset_at(selected[0].row())

    def _on_selection_changed(self, *_) -> None:
        row = self._selected_preset()
        self._current_preset_id = row.get("id") if row else None
        self.preset_selected.emit(self._current_preset_id)

    def _on_double_click(self, _index) -> None:
        row = self._selected_preset()
        if row:
            self._current_preset_id = row.get("id")
            self.preset_activated.emit(row.get("id"))

    def _on_apply(self) -> None:
        row = self._selected_preset()
        if row:
            self._current_preset_id = row.get("id")
            self.preset_activated.emit(row.get("id"))

    def _on_add(self) -> None:
        self.manage_requested.emit(None, "new")

    def _on_edit(self) -> None:
        row = self._selected_preset()
        if row:
            self.manage_requested.emit(row.get("id"), "edit")

    def _on_delete(self) -> None:
        row = self._selected_preset()
        if not row:
            return
        name = row.get("name", "")
        r = QMessageBox.question(
            self, "删除预设",
            f"确认删除预设「{name}」？此操作不可撤销。",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if r != QMessageBox.StandardButton.Yes:
            return
        if self._conn is None:
            return
        if not self.before_delete(row["id"]):
            return
        with transaction(self._conn):
            delete_preset(self._conn, name)
        if self._current_preset_id == row.get("id"):
            self._current_preset_id = None
        self.refresh()
        self.preset_selected.emit(self._current_preset_id)
