from __future__ import annotations

from PyQt6.QtCore import Qt, QAbstractTableModel, QModelIndex
from PyQt6.QtWidgets import (
    QDialog, QVBoxLayout, QLabel, QTableView,
    QHeaderView, QAbstractItemView, QDialogButtonBox,
    QWidget,
)

from src.services.mpls_parser import MplsInfo


def _fmt_duration(sec: float) -> str:
    if sec <= 0:
        return "—"
    h = int(sec // 3600)
    m = int((sec % 3600) // 60)
    s = int(sec % 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


_COLS = ["播放列表", "时长", "片段数", "片段文件"]


class _PlaylistModel(QAbstractTableModel):
    def __init__(self, playlists: list[MplsInfo]) -> None:
        super().__init__()
        self._rows = playlists

    def rowCount(self, parent=QModelIndex()) -> int:
        return len(self._rows)

    def columnCount(self, parent=QModelIndex()) -> int:
        return len(_COLS)

    def headerData(self, section: int, orientation, role=Qt.ItemDataRole.DisplayRole):
        if role == Qt.ItemDataRole.DisplayRole and orientation == Qt.Orientation.Horizontal:
            return _COLS[section]
        return None

    def data(self, index: QModelIndex, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        row = self._rows[index.row()]
        col = index.column()
        if role == Qt.ItemDataRole.DisplayRole:
            if col == 0:
                return row.name
            if col == 1:
                return _fmt_duration(row.duration_sec)
            if col == 2:
                return str(row.clip_count)
            if col == 3:
                return ", ".join(row.clip_items) if row.clip_items else "—"
        if role == Qt.ItemDataRole.UserRole:
            return row
        if role == Qt.ItemDataRole.FontRole and index.row() == 0:
            from PyQt6.QtGui import QFont
            f = QFont()
            f.setBold(True)
            return f
        return None

    def playlist_at(self, row: int) -> MplsInfo | None:
        if 0 <= row < len(self._rows):
            return self._rows[row]
        return None


class PlaylistDialog(QDialog):
    """Let the user choose which .mpls playlist to use for Blu-ray remux.

    The first row (longest playlist) is pre-selected as the default suggestion.
    """

    def __init__(self, playlists: list[MplsInfo], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("选择蓝光播放列表")
        self.setMinimumWidth(640)
        self._playlists = playlists
        self._selected: MplsInfo | None = playlists[0] if playlists else None
        self._setup_ui()

    def _setup_ui(self) -> None:
        layout = QVBoxLayout(self)

        layout.addWidget(QLabel(f"共 {len(self._playlists)} 个播放列表" if self._playlists else "未找到播放列表"))

        self._model = _PlaylistModel(self._playlists)
        self._table = QTableView()
        self._table.setModel(self._model)
        self._table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self._table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._table.verticalHeader().setVisible(False)
        self._table.horizontalHeader().setSectionResizeMode(
            3, QHeaderView.ResizeMode.Stretch
        )
        self._table.horizontalHeader().setSectionResizeMode(
            0, QHeaderView.ResizeMode.ResizeToContents
        )
        self._table.setAlternatingRowColors(True)
        self._table.selectionModel().selectionChanged.connect(self._on_selection)
        # Pre-select first row
        if self._playlists:
            self._table.selectRow(0)
        layout.addWidget(self._table)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        self._choose = buttons.button(QDialogButtonBox.StandardButton.Ok)
        self._choose.setText("选用播放列表")
        self._choose.setProperty("role", "primary")
        self._choose.setEnabled(self._selected is not None)
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("取消")
        layout.addWidget(buttons)

    def _on_selection(self) -> None:
        indexes = self._table.selectionModel().selectedRows()
        if indexes:
            self._selected = self._model.playlist_at(indexes[0].row())
        else:
            self._selected = None
        if hasattr(self, "_choose"):
            self._choose.setEnabled(self._selected is not None)

    def accept(self):
        if self._selected is not None:
            super().accept()

    def selected_playlist(self) -> MplsInfo | None:
        return self._selected
