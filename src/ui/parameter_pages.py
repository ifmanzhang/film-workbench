"""Stable parameter navigation; hidden pages retain their live controls."""
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QWidget, QVBoxLayout, QScrollArea, QTabBar, QStackedWidget, QFrame


class ParameterPages(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(0)
        self.tabs = QTabBar()
        self.tabs.setExpanding(False)
        self.stack = QStackedWidget()
        self._layout.addWidget(self.tabs)
        self._layout.addWidget(self.stack, 1)
        self.tabs.currentChanged.connect(self.stack.setCurrentIndex)
        self._pages = []

    def set_banner(self, widget):
        self._layout.insertWidget(0, widget)

    def add_page(self, title, sections):
        scroll = QScrollArea()
        scroll.setObjectName("processParamScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        container = QWidget()
        container.setObjectName("processParamContainer")
        layout = QVBoxLayout(container)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        for section in sections:
            layout.addWidget(section)
        layout.addStretch()
        scroll.setWidget(container)
        index = self.stack.addWidget(scroll)
        self.tabs.addTab(title)
        self._pages.append((scroll, sections))

        def update_badge():
            active = sum(bool(getattr(s, "_check", None)) and s.is_active() for s in sections)
            self.tabs.setTabText(index, f"{title} ({active})" if active else title)
        for section in sections:
            checkbox = getattr(section, "_check", None)
            if checkbox is not None:
                checkbox.toggled.connect(update_badge)
        update_badge()

    def ensureWidgetVisible(self, widget, xmargin=50, ymargin=50):
        for index, (scroll, sections) in enumerate(self._pages):
            for section in sections:
                if widget is section or section.isAncestorOf(widget):
                    self.tabs.setCurrentIndex(index)
                    section.set_expanded(True)
                    scroll.widget().layout().activate()
                    scroll.ensureWidgetVisible(section._header if widget is section else widget, xmargin, ymargin)
                    return

    def verticalScrollBar(self):
        return self.stack.currentWidget().verticalScrollBar()
