"""绘制委托：进度条 / 状态文字 / 行尾动作按钮。"""
from __future__ import annotations

from PyQt6.QtCore import Qt, QModelIndex, QRect
from PyQt6.QtGui import QPainter, QColor, QPen
from PyQt6.QtWidgets import (
    QStyledItemDelegate, QStyleOptionViewItem, QStyle, QApplication, QToolTip,
)

from .model import (
    COL_PROG, COL_STATUS, COL_ACTIONS,
    STATUS_COLOR, row_actions,
)
from src.ui.icons import standard_icon


class ActionDelegate(QStyledItemDelegate):
    """同时负责绘制进度条、状态文字、行尾动作按钮三种特殊单元格。"""

    def paint(self, painter: QPainter, option: QStyleOptionViewItem,
              index: QModelIndex) -> None:
        col = index.column()

        if col == COL_PROG:
            self._paint_progress(painter, option, index)
        elif col == COL_STATUS:
            self._paint_status(painter, option, index)
        elif col == COL_ACTIONS:
            self._paint_actions(painter, option, index)
        else:
            super().paint(painter, option, index)

    def sizeHint(self, option, index) -> None:
        sh = super().sizeHint(option, index)
        sh.setHeight(max(sh.height(), 28))
        return sh

    def helpEvent(self, event, view, option, index):
        if index.column() == COL_ACTIONS:
            actions = row_actions(index.data(Qt.ItemDataRole.UserRole + 1), paused=index.model().is_paused,
                                  retried=index.data(Qt.ItemDataRole.UserRole + 2))
            for (_, label, _), rect in zip(actions, self.action_rects(option.rect, len(actions))):
                if rect.contains(event.pos()):
                    QToolTip.showText(event.globalPos(), label, view)
                    return True
        return super().helpEvent(event, view, option, index)

    # ── 单元格绘制 ────────────────────────────────────────────────────────

    @staticmethod
    def _paint_progress(painter, option, index) -> None:
        value  = index.data(Qt.ItemDataRole.UserRole) or 0
        status = index.data(Qt.ItemDataRole.UserRole + 1) or "pending"
        rect   = option.rect.adjusted(4, 4, -4, -4)
        value = max(0, min(100, value))

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        track = QRect(rect.left(), rect.bottom() - 3, rect.width(), 3)
        painter.fillRect(track, QColor("#3c3c3c"))

        if value > 0:
            fill = track.adjusted(0, 0, -int(track.width() * (1 - value / 100)), 0)
            color = QColor(STATUS_COLOR.get(status, "#4a9eff"))
            painter.fillRect(fill, color)

        painter.setPen(QColor("#dddddd"))
        painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, f"{int(value)}%")
        painter.restore()

    @staticmethod
    def _paint_status(painter, option, index) -> None:
        status = index.data(Qt.ItemDataRole.DisplayRole) or ""
        raw    = index.data(Qt.ItemDataRole.UserRole + 1) or "pending"
        color  = QColor(STATUS_COLOR.get(raw, "#888888"))
        painter.save()
        painter.setPen(color)
        painter.drawText(option.rect, Qt.AlignmentFlag.AlignCenter, status)
        painter.restore()

    def _paint_actions(self, painter, option, index) -> None:
        status = index.data(Qt.ItemDataRole.UserRole + 1) or ""
        actions = row_actions(status, paused=index.model().is_paused, retried=index.data(Qt.ItemDataRole.UserRole + 2))
        if not actions:
            super().paint(painter, option, index)
            return
        rects = self.action_rects(option.rect, len(actions))
        hover = option.state & QStyle.StateFlag.State_MouseOver
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        for (key, label, color), rect in zip(actions, rects):
            button_rect = rect.adjusted(1, 1, -1, -1)
            bg = QColor(color)
            bg.setAlpha(24 if not hover else 52)
            border = QColor(color)
            border.setAlpha(150 if not hover else 220)
            painter.setBrush(bg)
            painter.setPen(QPen(border, 1))
            painter.drawRoundedRect(button_rect, 2, 2)
            icons = {"start": QStyle.StandardPixmap.SP_MediaPlay, "cancel": QStyle.StandardPixmap.SP_MediaStop,
                     "retry": QStyle.StandardPixmap.SP_BrowserReload, "delete": QStyle.StandardPixmap.SP_TrashIcon}
            icon = standard_icon(icons[key], color)
            icon.paint(painter, QRect(button_rect.center().x() - 8, button_rect.center().y() - 8, 16, 16))
        painter.restore()

    # ── 公共工具 ──────────────────────────────────────────────────────────

    @staticmethod
    def action_rects(cell: QRect, n: int) -> list[QRect]:
        """把动作单元格切成 n 个等宽小方块，便于点击命中判定。"""
        if n <= 0:
            return []
        margin = 2
        gap = 2
        w_total = cell.width() - margin * 2 - gap * (n - 1)
        w = max(20, w_total // n)
        h = cell.height() - margin * 2
        rects: list[QRect] = []
        x = cell.x() + margin
        y = cell.y() + margin
        for _ in range(n):
            rects.append(QRect(x, y, w, h))
            x += w + gap
        return rects
