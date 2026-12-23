"""Shared, bounded-width render controls for both preview surfaces."""
from math import isclose

from PyQt6.QtCore import QTime
from PyQt6.QtWidgets import QWidget, QHBoxLayout, QTimeEdit, QPushButton, QToolButton, QComboBox, QStyle

from src.ui.icons import standard_icon
from src.ui.style_roles import set_status_label
from src.ui.widgets import ElidedLabel


def bind_zoom_control(combo, *views):
    """Keep preset choices and wheel zoom in sync without resetting rendered frames."""
    def apply(index):
        if index not in (0, 1, 2):
            return
        for view in views:
            if index == 0:
                view.fit()
            else:
                view.zoom_to(1.0 if index == 1 else 4.0)

    def update(view):
        factor = view.transform().m11()
        index = 0 if view._fit_mode else 1 if isclose(factor, 1.0) else 2 if isclose(factor, 4.0) else -1
        combo.setPlaceholderText(f"{factor:.0%}")
        combo.setCurrentIndex(index)

    combo.activated.connect(apply)
    for view in views:
        view.zoom_changed.connect(lambda view=view: update(view))
    update(views[0])


def build_preview_controls(owner, refresh, *, status_name):
    bar = QWidget(owner)
    bar.setObjectName("previewControlBar")
    row = QHBoxLayout(bar)
    row.setContentsMargins(8, 8, 8, 8)
    row.setSpacing(6)
    owner._time_edit = QTimeEdit(QTime(0, 1, 0))
    owner._time_edit.setDisplayFormat("HH:mm:ss")
    owner._time_edit.setFixedSize(98, 30)
    owner._time_edit.setToolTip("预览时间点")
    owner._time_edit.setAccessibleName("预览时间点")
    row.addWidget(owner._time_edit)
    owner._refresh_btn = QPushButton("渲染")
    owner._refresh_btn.setProperty("role", "primary")
    owner._refresh_btn.setFixedWidth(70)
    owner._refresh_btn.clicked.connect(refresh)
    row.addWidget(owner._refresh_btn)
    owner._zoom_combo = QComboBox()
    owner._zoom_combo.addItems(["适应", "100%", "400%"])
    owner._zoom_combo.setFixedWidth(82)
    owner._zoom_combo.setToolTip("画面缩放")
    owner._zoom_combo.setAccessibleName("画面缩放")

    bind_zoom_control(owner._zoom_combo, owner._orig_view, owner._proc_view)
    row.addWidget(owner._zoom_combo)
    owner._diff_btn = QToolButton()
    owner._diff_btn.setIcon(standard_icon(QStyle.StandardPixmap.SP_FileDialogContentsView))
    owner._diff_btn.setFixedSize(30, 30)
    owner._diff_btn.setCheckable(True)
    owner._diff_btn.setEnabled(False)
    owner._diff_btn.setToolTip("差异图（变化放大 25 倍）")
    owner._diff_btn.setAccessibleName("差异图")
    owner._diff_btn.clicked.connect(owner._on_toggle_diff)
    row.addWidget(owner._diff_btn)
    status = ElidedLabel("—")
    status.setMinimumWidth(48)
    set_status_label(status, strong=True)
    setattr(owner, status_name, status)
    row.addWidget(status, 1)
    return bar
