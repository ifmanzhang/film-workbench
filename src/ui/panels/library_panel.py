from __future__ import annotations
from pathlib import Path

from PyQt6.QtCore import Qt, pyqtSignal, QSortFilterProxyModel
from PyQt6.QtGui import QStandardItemModel, QStandardItem
from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QTreeView, QLabel,
    QLineEdit, QAbstractItemView, QStyle, QApplication,
    QFileIconProvider, QPushButton,
)

import sqlite3


class LibraryPanel(QWidget):
    """Left panel: directory tree of folders that contain scanned media files.

    Only folders are shown.  Selecting a folder emits ``directory_selected``
    with that folder's absolute path; the main window routes this to
    :meth:`MediaList.load_by_directory` so the center panel shows the files.
    """

    # Kept for backward compatibility but no longer emitted from the tree
    # (file nodes were removed).  Other code paths may still rely on it.
    file_selected = pyqtSignal(int)
    # Emitted when the user clicks a folder node.  The value is an absolute
    # path string; downstream loads media files under that prefix.
    directory_selected = pyqtSignal(str)
    # 顶部"匹配剧集名"按钮点击时发出，主窗口接管 TMDB 匹配逻辑
    match_episodes_requested = pyqtSignal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._conn: sqlite3.Connection | None = None
        self._nodes: dict[str, QStandardItem] = {}
        self._leaf_dirs: frozenset[str] | None = None
        # 目录图标：让每个节点视觉上明确"我是文件夹"。剧集发布组的目录命名
        # 习惯和文件名一样（包含分辨率/编码 release-tag），不加图标用户会
        # 把文件夹误认为文件。
        icon_provider = QFileIconProvider()
        self._folder_icon = icon_provider.icon(QFileIconProvider.IconType.Folder)
        if self._folder_icon.isNull():
            # 备用：Qt 标准样式里的目录图标
            self._folder_icon = QApplication.style().standardIcon(
                QStyle.StandardPixmap.SP_DirIcon
            )
        self._drive_icon = icon_provider.icon(QFileIconProvider.IconType.Drive)
        if self._drive_icon.isNull():
            self._drive_icon = QApplication.style().standardIcon(
                QStyle.StandardPixmap.SP_DriveHDIcon
            )
        self._setup_ui()

    def _setup_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        # 顶部条：搜索框 + 匹配剧集名按钮
        top_bar = QHBoxLayout()
        top_bar.setContentsMargins(8, 6, 8, 6)
        top_bar.setSpacing(4)

        self._search = QLineEdit()
        self._search.setPlaceholderText("搜索目录…")
        self._search.setClearButtonEnabled(True)
        self._search.setFixedHeight(26)
        self._search.textChanged.connect(self._on_search)
        top_bar.addWidget(self._search, 1)

        self._match_btn = QPushButton("匹配剧集名")
        self._match_btn.setProperty("role", "compact")
        self._match_btn.setFixedHeight(26)
        self._match_btn.setEnabled(False)
        self._match_btn.setToolTip(
            "通过 TMDB 自动匹配选中文件的剧集标题（需配置 API Key）"
        )
        self._match_btn.clicked.connect(self.match_episodes_requested.emit)
        layout.addLayout(top_bar)
        layout.addWidget(self._match_btn)

        self._model = QStandardItemModel()
        self._model.setHorizontalHeaderLabels(["媒体库"])

        self._proxy = QSortFilterProxyModel()
        self._proxy.setSourceModel(self._model)
        self._proxy.setRecursiveFilteringEnabled(True)
        self._proxy.setFilterCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        self._proxy.setFilterKeyColumn(0)

        self._tree = QTreeView()
        self._tree.setObjectName("libraryTree")
        self._tree.setModel(self._proxy)
        self._tree.setHeaderHidden(True)
        self._tree.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._tree.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        # 紧贴左边：缩小每级缩进 + 去掉 item 左 padding。保留根节点的展开箭头。
        self._tree.setIndentation(12)
        self._tree.setRootIsDecorated(True)
        self._tree.clicked.connect(self._on_clicked)
        layout.addWidget(self._tree)

    def set_connection(self, conn: sqlite3.Connection) -> None:
        if conn is not self._conn:
            self._nodes.clear()
            self._leaf_dirs = None
            self._model.clear()
            self._model.setHorizontalHeaderLabels(["媒体库"])
        self._conn = conn
        self.refresh()

    def refresh(self) -> None:
        """Update changed folders while preserving surviving indexes and expansion."""
        if self._conn is None:
            return
        rows = self._conn.execute(
            "SELECT DISTINCT path FROM media_files"
        ).fetchall()
        leaf_dirs = frozenset(str(Path(r["path"]).parent) for r in rows)
        if leaf_dirs == self._leaf_dirs:
            return
        first_load = self._leaf_dirs is None
        wanted = set(leaf_dirs)
        for leaf in leaf_dirs:
            wanted.update(str(parent) for parent in Path(leaf).parents)
        root_item = self._model.invisibleRootItem()
        # Remove descendants first so no cached item refers to a deleted parent.
        for path in sorted(self._nodes.keys() - wanted, key=lambda p: len(Path(p).parts), reverse=True):
            node = self._nodes.pop(path)
            parent = node.parent()
            (parent if parent is not None else root_item).removeRow(node.row())
        for leaf in sorted(leaf_dirs):
            self._ensure_chain(Path(leaf), self._nodes, root_item)
        self._model.sort(0)
        self._leaf_dirs = leaf_dirs
        if self._search.text():
            self._tree.expandAll()
        elif first_load:
            self._tree.expandToDepth(1)

    def contains_directory(self, directory: str) -> bool:
        return str(Path(directory)) in self._nodes

    def _ensure_chain(
        self,
        path: Path,
        nodes: dict[str, QStandardItem],
        root_item: QStandardItem,
    ) -> QStandardItem:
        """Recursively ensure all ancestors exist and return the node for ``path``."""
        key = str(path)
        if key in nodes:
            return nodes[key]

        parent = path.parent
        # Filesystem roots (e.g. "C:\\") have parent == self.
        if parent == path:
            label = key  # drive letter / root marker
            node = QStandardItem(self._drive_icon, label)
            node.setData(key, Qt.ItemDataRole.UserRole)
            node.setToolTip(key)
            node.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
            root_item.appendRow(node)
        else:
            parent_node = self._ensure_chain(parent, nodes, root_item)
            label = path.name or key
            node = QStandardItem(self._folder_icon, label)
            node.setData(key, Qt.ItemDataRole.UserRole)
            node.setToolTip(key)
            node.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
            parent_node.appendRow(node)

        nodes[key] = node
        return node

    def _on_clicked(self, index) -> None:
        source_index = self._proxy.mapToSource(index)
        item = self._model.itemFromIndex(source_index)
        if item is None:
            return
        dir_path = item.data(Qt.ItemDataRole.UserRole)
        if isinstance(dir_path, str) and dir_path:
            self.directory_selected.emit(dir_path)

    def _on_search(self, text: str) -> None:
        self._proxy.setFilterFixedString(text)
        if text:
            self._tree.expandAll()
        else:
            self._tree.expandToDepth(1)

    def set_match_button(self, *, enabled: bool, text: str, tooltip: str = "") -> None:
        """外部更新顶部"匹配剧集名"按钮的可用状态和文字（主窗口根据选中文件调用）。"""
        self._match_btn.setEnabled(enabled)
        self._match_btn.setText(text)
        if tooltip:
            self._match_btn.setToolTip(tooltip)
