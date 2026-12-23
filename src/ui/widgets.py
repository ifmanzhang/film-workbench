"""Reusable dark-themed UI widgets shared across Film dialogs."""
from __future__ import annotations

from PyQt6.QtCore import Qt, QSize, pyqtSignal
from PyQt6.QtGui import QPainter, QWheelEvent, QPixmap, QColor
from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QCheckBox,
    QGraphicsView, QGraphicsScene, QGraphicsPixmapItem, QSizePolicy,
    QComboBox, QToolButton, QStyle,
)


class ElidedLabel(QLabel):
    """Keep the full value accessible without letting long paths widen a panel."""

    def __init__(self, text="", parent=None):
        super().__init__(text, parent)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self.setMinimumWidth(0)
        self.setToolTip(text)

    def setText(self, text):
        super().setText(text)
        self.setToolTip(text)

    def minimumSizeHint(self):
        return QSize(0, self.fontMetrics().height() + 4)

    def paintEvent(self, event):
        painter = QPainter(self)
        text = self.fontMetrics().elidedText(self.text(), Qt.TextElideMode.ElideMiddle, self.contentsRect().width())
        painter.setPen(self.palette().color(self.foregroundRole()))
        painter.drawText(self.contentsRect(), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, text)


class NoWheelComboBox(QComboBox):
    """QComboBox 子类：滚轮事件不切换当前项，而是冒泡给上层 QScrollArea。

    解决"鼠标停在下拉框上时滚动被拦截"的问题。
    """

    def wheelEvent(self, e: QWheelEvent) -> None:
        e.ignore()


def install_empty_state(view, text):
    """Center a mouse-transparent status in a table without adding placeholder rows."""
    label = QLabel(text, view.viewport())
    label.setAlignment(Qt.AlignmentFlag.AlignCenter)
    label.setWordWrap(True)
    label.setProperty("role", "hint")
    label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
    layout = QVBoxLayout(view.viewport())
    layout.setContentsMargins(20, 20, 20, 20)
    layout.addWidget(label)
    model = view.model()

    def update(*_):
        label.setVisible(model.rowCount() == 0)

    for signal in (model.rowsInserted, model.rowsRemoved, model.modelReset, model.layoutChanged):
        signal.connect(update)
    update()
    return label


class CollapsibleSection(QWidget):
    """Dark-themed accordion: header with optional activation checkbox + collapse toggle."""

    def __init__(self, title: str, expanded: bool = True,
                 activatable: bool = False, parent=None) -> None:
        super().__init__(parent)
        self._expanded   = expanded
        self._activatable = activatable
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        hdr = QWidget(self)
        hdr.setFixedHeight(34)
        hdr.setObjectName("collapsibleHeader")
        hdr.setProperty("active", False)
        self._header = hdr
        hl = QHBoxLayout(hdr)
        hl.setContentsMargins(8, 0, 8, 0)
        hl.setSpacing(6)

        if activatable:
            self._check = QCheckBox(hdr)
            self._check.setChecked(False)
            self._check.setProperty("role", "sectionToggle")
            self._check.setAccessibleName("启用" + title)
            self._check.setToolTip("启用" + title)
            self._check.toggled.connect(self._on_activate_toggled)
            hl.addWidget(self._check)
        else:
            self._check = None

        self._title_lbl = QLabel(title, hdr)
        self._title_lbl.setProperty("role", "sectionTitle")
        self._title_lbl.setProperty(
            "state", "inactive" if activatable else "static"
        )
        hl.addWidget(self._title_lbl, stretch=1)

        self._collapse_btn = QToolButton(hdr)
        self._collapse_btn.setFixedSize(24, 24)
        self._collapse_btn.setProperty("role", "sectionArrow")
        self._collapse_btn.clicked.connect(self._toggle)
        hl.addWidget(self._collapse_btn)
        self._update_collapse_button()

        hdr.setCursor(Qt.CursorShape.PointingHandCursor)
        hdr.mousePressEvent = lambda _e: self._toggle()

        root.addWidget(hdr)

        self._body = QWidget(self)
        self._body.setObjectName("collapsibleBody")
        self._body_layout = QVBoxLayout(self._body)
        self._body_layout.setContentsMargins(10, 8, 10, 10)
        self._body_layout.setSpacing(6)
        self._body_layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        self._body.setVisible(expanded)
        root.addWidget(self._body)

    def _on_activate_toggled(self, checked: bool) -> None:
        self._header.setProperty("active", checked)
        self._title_lbl.setProperty("state", "active" if checked else "inactive")
        self._refresh_style(self._header)
        self._refresh_style(self._title_lbl)
        self.set_expanded(checked)

    @staticmethod
    def _refresh_style(widget: QWidget) -> None:
        widget.style().unpolish(widget)
        widget.style().polish(widget)
        widget.update()

    def is_active(self) -> bool:
        return self._check.isChecked() if self._check else True

    def _toggle(self) -> None:
        self.set_expanded(not self._expanded)

    def set_expanded(self, v: bool) -> None:
        self._expanded = v
        self._body.setVisible(v)
        self._update_collapse_button()

    def _update_collapse_button(self):
        from src.ui.icons import standard_icon
        self._collapse_btn.setIcon(standard_icon(QStyle.StandardPixmap.SP_ArrowDown if self._expanded else QStyle.StandardPixmap.SP_ArrowRight))
        text = ("收起" if self._expanded else "展开") + self._title_lbl.text()
        self._collapse_btn.setAccessibleName(text)
        self._collapse_btn.setToolTip(text)

    def add_widget(self, w: QWidget) -> None:
        self._body_layout.addWidget(w)

    def add_layout(self, lay) -> None:
        self._body_layout.addLayout(lay)

    def body(self) -> QWidget:
        return self._body


class _SyncView(QGraphicsView):
    """Zoomable graphics view that mirrors pan/zoom to a linked partner view."""

    zoom_changed = pyqtSignal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._partner: _SyncView | None = None
        self._syncing = False
        self._fit_mode = True
        self._fitting = False
        self.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.setResizeAnchor(QGraphicsView.ViewportAnchor.AnchorViewCenter)
        self.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setScene(QGraphicsScene(self))
        self._item: QGraphicsPixmapItem | None = None
        self._placeholder = ""

    def set_partner(self, p: _SyncView) -> None:
        self._partner = p

    def set_image(self, path: str, fit: bool | None = None) -> None:
        px = QPixmap(path)
        if px.isNull():
            return
        self.scene().clear()
        self._item = self.scene().addPixmap(px)
        self.scene().setSceneRect(self._item.boundingRect())
        if fit is None:
            fit = self._fit_mode
        if fit:
            self.fit()
        self._placeholder = ""

    def set_placeholder(self, text: str) -> None:
        self._placeholder = text
        self.scene().clear()
        self._item = None
        self.viewport().update()

    def fit(self) -> None:
        self._fit_mode = True
        if self._item and not self._fitting:
            self._fitting = True
            try:
                self.fitInView(self._item, Qt.AspectRatioMode.KeepAspectRatio)
            finally:
                self._fitting = False
        self.zoom_changed.emit()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if self._fit_mode:
            self.fit()

    def zoom_to(self, factor: float) -> None:
        """Zoom to an absolute scale factor, keeping the current viewport center.

        factor=1.0 → 1:1 (same as resetTransform),  factor=4.0 → 400%.
        """
        self._fit_mode = False
        center = self.mapToScene(self.viewport().rect().center())
        self.resetTransform()
        self.scale(factor, factor)
        self.centerOn(center)
        self.zoom_changed.emit()

    def wheelEvent(self, e: QWheelEvent) -> None:
        self._fit_mode = False
        f = 1.18 if e.angleDelta().y() > 0 else 1 / 1.18
        self.scale(f, f)
        if self._partner and not self._partner._syncing:
            self._partner._fit_mode = False
            self._syncing = True
            self._partner.setTransform(self.transform())
            self._partner.horizontalScrollBar().setValue(self.horizontalScrollBar().value())
            self._partner.verticalScrollBar().setValue(self.verticalScrollBar().value())
            self._syncing = False
            self._partner.zoom_changed.emit()
        self.zoom_changed.emit()

    def scrollContentsBy(self, dx: int, dy: int) -> None:
        super().scrollContentsBy(dx, dy)
        if self._partner and not self._syncing and not self._partner._syncing:
            self._partner._syncing = True
            self._partner.horizontalScrollBar().setValue(self.horizontalScrollBar().value())
            self._partner.verticalScrollBar().setValue(self.verticalScrollBar().value())
            self._partner._syncing = False

    def drawForeground(self, painter, rect) -> None:
        if self._placeholder and not self._item:
            painter.setPen(QColor("#666666"))
            painter.drawText(
                self.mapToScene(self.viewport().rect()).boundingRect(),
                Qt.AlignmentFlag.AlignCenter, self._placeholder,
            )
