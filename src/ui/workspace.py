"""Persistent workspaces: navigation never recreates a user's draft or selection."""
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QSplitter, QStackedWidget,
    QTabBar, QLabel, QToolButton, QMenu, QStyle,
)

from src.ui.icons import standard_icon


def _split(orientation, widgets, sizes):
    splitter = QSplitter(orientation)
    splitter.setHandleWidth(4)
    splitter.setChildrenCollapsible(False)
    for widget in widgets:
        splitter.addWidget(widget)
    splitter.setSizes(sizes)
    return splitter


def build_workspaces(window):
    root = QWidget()
    layout = QVBoxLayout(root)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(0)
    bar = QWidget()
    bar.setObjectName("workspaceNavigation")
    nav = QHBoxLayout(bar)
    nav.setContentsMargins(16, 8, 16, 8)
    nav.setSpacing(24)
    brand = QLabel("Film")
    brand.setObjectName("workspaceBrand")
    nav.addWidget(brand)
    window._view_tabs = QTabBar()
    window._view_tabs.setObjectName("workspaceTabs")
    window._view_tabs.setExpanding(False)
    for title in ("媒体库", "处理设置", "任务队列"):
        window._view_tabs.addTab(title)
    nav.addWidget(window._view_tabs)
    nav.addStretch()
    add = QToolButton()
    add.setText("添加媒体")
    add.setIcon(standard_icon(QStyle.StandardPixmap.SP_FileDialogNewFolder))
    add.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
    add.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
    menu = QMenu(add)
    menu.addAction("添加文件…", window._on_add_files)
    menu.addAction("扫描目录…", window._on_scan)
    add.setMenu(menu)
    nav.addWidget(add)
    layout.addWidget(bar)

    window._workspace = QStackedWidget()
    media = _split(Qt.Orientation.Vertical, [
        window._wrap_panel("媒体文件", window._media_list),
        window._wrap_panel("所选媒体的轨道", window._stream_panel),
    ], [320, 290])
    library = _split(Qt.Orientation.Horizontal, [
        window._wrap_panel("目录", window._library), media,
    ], [240, 1100])
    processing = _split(Qt.Orientation.Horizontal, [
        window._wrap_panel("预设", window._preset_browser),
        window._wrap_panel("当前配置", window._preset_param_panel),
        window._wrap_panel("画面预览", window._preview_panel),
    ], [190, 570, 600])
    window._workspace.addWidget(library)
    window._workspace.addWidget(processing)
    window._workspace.addWidget(window._wrap_panel("任务队列", window._job_panel))
    window._view_tabs.currentChanged.connect(window._workspace.setCurrentIndex)
    layout.addWidget(window._workspace, 1)
    return root
