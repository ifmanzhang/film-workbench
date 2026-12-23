"""Theme-aware native icons, shared by toolbars and table delegates."""
from functools import lru_cache

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor, QIcon, QPainter, QPixmap
from PyQt6.QtWidgets import QApplication, QStyle


@lru_cache(maxsize=64)
def standard_icon(symbol: QStyle.StandardPixmap, color: str = "#d8d8d8") -> QIcon:
    source = QApplication.style().standardIcon(symbol)
    icon = QIcon()
    monochrome = symbol in {
        QStyle.StandardPixmap.SP_MediaPlay, QStyle.StandardPixmap.SP_MediaPause,
        QStyle.StandardPixmap.SP_MediaStop, QStyle.StandardPixmap.SP_BrowserReload,
        QStyle.StandardPixmap.SP_TrashIcon, QStyle.StandardPixmap.SP_DialogResetButton,
        QStyle.StandardPixmap.SP_ArrowDown, QStyle.StandardPixmap.SP_ArrowUp,
        QStyle.StandardPixmap.SP_ArrowRight,
    }
    for size in (16, 32, 64):
        for mode, tint in ((QIcon.Mode.Normal, color), (QIcon.Mode.Active, "#ffffff"),
                           (QIcon.Mode.Disabled, "#626262")):
            pixmap = QPixmap(size, size)
            pixmap.fill(Qt.GlobalColor.transparent)
            painter = QPainter(pixmap)
            if not monochrome and mode == QIcon.Mode.Disabled:
                painter.setOpacity(0.38)
            painter.drawPixmap(0, 0, source.pixmap(size, size))
            if monochrome:
                painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceIn)
                painter.fillRect(pixmap.rect(), QColor(tint))
            painter.end()
            icon.addPixmap(pixmap, mode)
    return icon
