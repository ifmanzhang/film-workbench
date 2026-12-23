"""Reproduce the tiny theme glyphs from Qt's built-in Fusion icon set."""
from pathlib import Path

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QColor, QPainter
from PyQt6.QtWidgets import QApplication, QStyle


def main():
    app = QApplication([])
    app.setStyle("Fusion")
    target = Path(__file__).resolve().parents[1] / "src/ui/assets"
    target.mkdir(exist_ok=True)
    for name, symbol in (("arrow-down", QStyle.StandardPixmap.SP_ArrowDown),
                         ("arrow-right", QStyle.StandardPixmap.SP_ArrowRight),
                         ("arrow-up", QStyle.StandardPixmap.SP_ArrowUp),
                         ("check", QStyle.StandardPixmap.SP_DialogApplyButton)):
        pixmap = app.style().standardIcon(symbol).pixmap(32, 32)
        painter = QPainter(pixmap)
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceIn)
        painter.fillRect(pixmap.rect(), QColor("#d8d8d8"))
        painter.end()
        assert pixmap.save(str(target / (name + ".png")))


if __name__ == "__main__":
    main()
