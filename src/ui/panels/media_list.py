from __future__ import annotations
from pathlib import Path

from PyQt6.QtCore import Qt, pyqtSignal, QModelIndex, QSortFilterProxyModel, QSignalBlocker
from PyQt6.QtGui import QActionGroup
from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QTableView, QHeaderView,
    QAbstractItemView, QLabel, QLineEdit, QPushButton, QToolButton, QMenu, QStyle,
)
from src.ui.keyed_table_model import KeyedTableModel
from src.ui.icons import standard_icon
from src.ui.widgets import install_empty_state
from src.ui.style_roles import set_status_label
from src.services.library_query import library_rows, hdr_class, resolution_class
from src.services.episode_filter import parse_episode_ranges, matches_episode

import sqlite3


_COLS = ["标题", "容器", "时长", "大小", "路径"]
_COL_CONTAINER = 1
_COL_DURATION = 2
_COL_SIZE = 3
_COL_PATH = 4
_METADATA_WIDTHS = {
    _COL_CONTAINER: 80,
    _COL_DURATION: 72,
    _COL_SIZE: 86,
}


def _fmt_duration(sec: float | None) -> str:
    if sec is None:
        return "—"
    h = int(sec // 3600)
    m = int((sec % 3600) // 60)
    s = int(sec % 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def _fmt_size(b: int | None) -> str:
    if b is None:
        return "—"
    for unit in ("B", "KB", "MB", "GB"):
        if b < 1024:
            return f"{b:.1f} {unit}"
        b /= 1024
    return f"{b:.1f} TB"


class _MediaTableModel(KeyedTableModel):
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
                return row["title"] or Path(row["path"]).stem
            if col == 1:
                return (row["container"] or "—").upper()
            if col == 2:
                return _fmt_duration(row["duration_sec"])
            if col == 3:
                return _fmt_size(row["file_size_bytes"])
            if col == 4:
                return row["path"]
        if role == Qt.ItemDataRole.UserRole:
            return row["id"]
        if role == Qt.ItemDataRole.UserRole + 1:
            if col in (_COL_DURATION, _COL_SIZE):
                return row["duration_sec" if col == _COL_DURATION else "file_size_bytes"] or 0
            return str(self.data(index, Qt.ItemDataRole.DisplayRole)).casefold()
        if role == Qt.ItemDataRole.ToolTipRole:
            title = row["title"] or Path(row["path"]).stem
            picture = f"\n{hdr_class(row)} · {row.get('width') or '?'} x {row.get('height') or '?'}" if row.get("video_count") else ""
            return f"{title}{picture}\n{row['path']}"
        return None


class _MediaFilter(QSortFilterProxyModel):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.query = ""
        self.episode_ranges = ()
        self.episode_error = ""
        self.criteria = {"hdr": "", "resolution": "", "subtitles": ""}
        self.setSortRole(Qt.ItemDataRole.UserRole + 1)
        self.setDynamicSortFilter(True)

    def filterAcceptsRow(self, source_row, parent):
        row = self.sourceModel()._rows[source_row]
        if self.episode_error or not matches_episode(row, self.episode_ranges):
            return False
        haystack = f"{row.get('title') or ''} {row['path']}".casefold()
        if any(term not in haystack for term in self.query.casefold().split()):
            return False
        hdr, resolution, subtitles = (self.criteria[key] for key in ("hdr", "resolution", "subtitles"))
        if hdr and hdr_class(row) != hdr:
            return False
        if resolution and resolution_class(row) != resolution:
            return False
        if subtitles == "missing" and (not row.get("video_count") or row.get("subtitle_count")):
            return False
        if subtitles == "present" and not row.get("subtitle_count"):
            return False
        return True


class MediaList(QWidget):
    """Center panel: table of all media files (or filtered by library selection)."""

    media_selected = pyqtSignal(int)        # emits single media_files.id (backwards compat)
    media_multi_selected = pyqtSignal(list) # emits list[int] of all selected ids
    # 用户在顶部"剧集名输入"按下"应用为剧名"或"应用为集名"按钮时发出
    apply_series_requested = pyqtSignal(str)
    apply_episode_requested = pyqtSignal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._conn: sqlite3.Connection | None = None
        self._loading = False
        self._setup_ui()

    def _setup_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        search_bar = QHBoxLayout()
        search_bar.setContentsMargins(4, 4, 4, 4)
        search_bar.setSpacing(4)
        self._search = QLineEdit()
        self._search.setPlaceholderText("搜索标题或文件名…")
        self._search.setClearButtonEnabled(True)
        self._search.setAccessibleName("搜索媒体")
        search_bar.addWidget(self._search, 1)
        self._episode_filter = QLineEdit()
        self._episode_filter.setPlaceholderText("集数：1-5,8,12")
        self._episode_filter.setAccessibleName("集数范围")
        self._episode_filter.setToolTip(
            "按文件名中的集数筛选；无法识别时使用标题。范围含首尾，留空显示全部。\n"
            "作用于当前目录中的所有季；只处理手动选中的可见文件。"
        )
        self._episode_filter.setClearButtonEnabled(True)
        # One extra character lets the parser reject overlong pasted input.
        self._episode_filter.setMaxLength(257)
        self._episode_filter.setMinimumWidth(140)
        self._episode_filter.setMaximumWidth(168)
        search_bar.addWidget(self._episode_filter)
        self._filter_button = QToolButton()
        self._filter_button.setIcon(standard_icon(QStyle.StandardPixmap.SP_FileDialogDetailedView))
        self._filter_button.setAccessibleName("筛选媒体")
        self._filter_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        filter_menu = QMenu(self._filter_button)
        self._filter_actions = {}
        for key, title, options in (
            ("hdr", "动态范围", (("全部", ""), ("SDR", "SDR"), ("HDR10", "HDR10"), ("HLG", "HLG"), ("Dolby Vision", "DV"), ("未知 / 无视频", "unknown"))),
            ("resolution", "分辨率", (("全部", ""), ("4K 及以上", "2160"), ("1080p 至 4K 以下", "1080"), ("低于 1080p", "below1080"), ("未知", "unknown"))),
            ("subtitles", "内嵌字幕", (("全部", ""), ("有字幕", "present"), ("无内嵌字幕", "missing"))),
        ):
            submenu = filter_menu.addMenu(title)
            group = QActionGroup(submenu)
            group.setExclusive(True)
            for label, value in options:
                action = submenu.addAction(label)
                action.setCheckable(True)
                action.setChecked(not value)
                group.addAction(action)
                action.triggered.connect(lambda _checked=False, k=key, v=value: self._set_filter(k, v))
                self._filter_actions[(key, value)] = action
        filter_menu.addSeparator()
        filter_menu.addAction("清除筛选", self._clear_filters)
        self._filter_button.setMenu(filter_menu)
        search_bar.addWidget(self._filter_button)
        layout.addLayout(search_bar)

        # ── 顶部：剧集名手动输入 + 应用为剧名 / 应用为集名 按钮 ──────────────
        top_bar = QHBoxLayout()
        self._metadata_bar = top_bar
        top_bar.setContentsMargins(4, 4, 4, 4)
        top_bar.setSpacing(4)

        self._name_input = QLineEdit()
        self._name_input.setPlaceholderText("手动输入剧名或集名 ...")
        self._name_input.setFixedHeight(26)
        self._name_input.returnPressed.connect(self._on_apply_series)
        top_bar.addWidget(self._name_input, 1)

        apply_series_btn = QPushButton("应用为剧名")
        apply_series_btn.setProperty("role", "compact")
        apply_series_btn.setFixedHeight(26)
        apply_series_btn.setToolTip(
            "把输入文本作为剧名，应用到当前选中的所有文件的 title 字段（替换剧名部分）"
        )
        apply_series_btn.clicked.connect(self._on_apply_series)
        top_bar.addWidget(apply_series_btn, 0)

        apply_ep_btn = QPushButton("应用为集名")
        apply_ep_btn.setProperty("role", "compact")
        apply_ep_btn.setFixedHeight(26)
        apply_ep_btn.setToolTip(
            "把输入文本作为集名（episode title），替换当前选中文件 title 中的集名部分"
        )
        apply_ep_btn.clicked.connect(self._on_apply_episode)
        top_bar.addWidget(apply_ep_btn, 0)

        layout.addLayout(top_bar)

        self._model = _MediaTableModel()
        self._proxy = _MediaFilter(self)
        self._proxy.setSourceModel(self._model)

        self._table = QTableView()
        self._table.setModel(self._proxy)
        self._empty_label = install_empty_state(self._table, "当前视图没有媒体")
        self._table.setSortingEnabled(True)
        self._table.sortByColumn(0, Qt.SortOrder.AscendingOrder)
        self._table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self._table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._table.setAlternatingRowColors(True)
        self._table.setTextElideMode(Qt.TextElideMode.ElideRight)
        self._table.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        header = self._table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for column, width in _METADATA_WIDTHS.items():
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.Fixed)
            self._table.setColumnWidth(column, width)
        self._table.setColumnHidden(_COL_PATH, True)
        self._table.verticalHeader().setVisible(False)
        self._table.selectionModel().selectionChanged.connect(self._on_selection)
        layout.addWidget(self._table)

        self._status = QLabel("0 个文件")
        self._status.setContentsMargins(4, 2, 4, 2)
        self._status.setAlignment(Qt.AlignmentFlag.AlignRight)
        self._status.setWordWrap(True)
        layout.addWidget(self._status)
        self._search.textChanged.connect(self._apply_filters)
        self._episode_filter.textChanged.connect(self._apply_filters)
        self._update_status()

    def set_connection(self, conn: sqlite3.Connection) -> None:
        self._conn = conn
        self.load_all()

    def load_all(self) -> None:
        self._load()

    def load_by_directory(self, directory: str) -> None:
        """Load every media file whose path lies under ``directory`` (recursive)."""
        self._load(directory=directory)

    def _load(self, **criteria):
        if self._conn is None:
            return
        self._loading = True
        try:
            with QSignalBlocker(self._table.selectionModel()):
                self._model.load(library_rows(self._conn, **criteria))
        finally:
            self._loading = False
        self._on_selection()

    def _set_filter(self, key, value):
        self._proxy.criteria[key] = value
        self._filter_actions[(key, value)].setChecked(True)
        self._apply_filters()

    def _clear_filters(self):
        with QSignalBlocker(self._episode_filter):
            self._episode_filter.clear()
        for key in self._proxy.criteria:
            self._proxy.criteria[key] = ""
            self._filter_actions[(key, "")].setChecked(True)
        self._apply_filters()

    def _apply_filters(self):
        with QSignalBlocker(self._table.selectionModel()):
            self._proxy.query = self._search.text()
            try:
                self._proxy.episode_ranges = parse_episode_ranges(self._episode_filter.text())
                self._proxy.episode_error = ""
            except ValueError as exc:
                self._proxy.episode_ranges = ()
                self._proxy.episode_error = str(exc)
            self._proxy.invalidateFilter()
        self._on_selection()

    def _update_status(self) -> None:
        total = self._model.rowCount()
        error = self._proxy.episode_error
        self._status.setText(error or f"已选 {len(self.selected_ids())} · 显示 {self._proxy.rowCount()} / {total}")
        set_status_label(self._status, "error" if error else "muted")
        active = [self._filter_actions[(key, value)].text() for key, value in self._proxy.criteria.items() if value]
        if self._episode_filter.text().strip():
            active.append("集数：" + self._episode_filter.text().strip())
        self._filter_button.setToolTip("筛选媒体" + ("：" + " · ".join(active) if active else ""))
        self._filter_button.setProperty("activeFilter", bool(active))
        self._filter_button.style().unpolish(self._filter_button)
        self._filter_button.style().polish(self._filter_button)

    def _on_apply_series(self) -> None:
        text = self._name_input.text().strip()
        if not text:
            return
        self.apply_series_requested.emit(text)

    def _on_apply_episode(self) -> None:
        text = self._name_input.text().strip()
        if not text:
            return
        self.apply_episode_requested.emit(text)

    def show_single(self, media_id: int) -> None:
        self._load(media_id=media_id)
        if self._proxy.rowCount():
            self._table.selectRow(0)
        self._update_status()

    def selected_ids(self):
        return [index.data(Qt.ItemDataRole.UserRole) for index in self._table.selectionModel().selectedRows()]

    def selection_summary(self, ids):
        rows = [self._model._rows[self._model._index_by_id[mid]] for mid in ids if mid in self._model._index_by_id]
        parts = [f"已选 {len(ids)} 项"]
        if rows:
            ranges = {hdr_class(row) for row in rows}
            sizes = {(row.get("width"), row.get("height")) for row in rows}
            parts.append("动态范围混合" if len(ranges) > 1 else next(iter(ranges)).replace("unknown", "视频信息未知"))
            if len(sizes) > 1:
                parts.append("分辨率混合")
            elif rows[0].get("width") and rows[0].get("height"):
                parts.append(f"{rows[0]['width']} x {rows[0]['height']}")
        return " · ".join(parts) if ids else "未选择媒体"

    def _on_selection(self) -> None:
        if self._loading:
            return
        ids = self.selected_ids()
        self._update_status()
        self.media_multi_selected.emit(ids)
        if len(ids) == 1:
            self.media_selected.emit(ids[0])
