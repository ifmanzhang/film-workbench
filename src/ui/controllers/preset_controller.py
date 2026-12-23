"""预设增删改查 + 主窗口 PresetBrowser 联动。"""
from __future__ import annotations

import sqlite3
from typing import Optional

from PyQt6.QtCore import QObject, pyqtSignal
from PyQt6.QtWidgets import QWidget


class PresetController(QObject):
    """把预设相关的 UI 副作用集中在一处。

    - 转发 PresetBrowser 的刷新调用；
    - 打开 :class:`ProcessDialog` 作为预设编辑器，保存后回连刷新 browser；
    - 按名查找/选中预设。
    """

    presets_changed = pyqtSignal()

    def __init__(self,
                 window: QWidget,
                 conn: sqlite3.Connection,
                 browser,
                 tool_status_getter,
                 status_bar) -> None:
        super().__init__(window)
        self._window = window
        self._conn = conn
        self._browser = browser
        self._tool_status_getter = tool_status_getter
        self._status_bar = status_bar

    # ── public ───────────────────────────────────────────────────────────────

    def refresh(self) -> None:
        self._browser.refresh()
        self.presets_changed.emit()

    def select_by_name(self, name: str) -> bool:
        # 在 browser 内部查找
        pid = None
        for i in range(self._browser._model.rowCount()):
            row = self._browser._model.preset_at(i)
            if row and row.get("name") == name:
                pid = row.get("id")
                break
        if pid is not None:
            self._browser.set_current_preset(pid)
            return True
        return False

    def current_preset_id(self) -> Optional[int]:
        return self._browser.current_preset_id()

    def current_preset_name(self) -> str:
        return self._browser.current_preset_name()

    def lookup_preset(self, preset_id: int) -> Optional[sqlite3.Row]:
        return self._conn.execute(
            "SELECT operation, params, name FROM presets WHERE id=?", (preset_id,)
        ).fetchone()

    def open_editor(self, sample_media_id: int, preset_name: str = "") -> None:
        """打开 ProcessDialog 作为预设编辑器；保存后自动刷新 browser。"""
        from src.ui.dialogs import ProcessDialog
        dlg = ProcessDialog(
            self._conn, sample_media_id, self._window,
            tool_status=self._tool_status_getter(),
            preset_name=preset_name,
        )
        dlg.preset_saved.connect(self._on_preset_saved)
        dlg.exec()

    # ── slots ────────────────────────────────────────────────────────────────

    def _on_preset_saved(self, name: str) -> None:
        self.refresh()
        self.select_by_name(name)
        if self._status_bar is not None:
            self._status_bar.showMessage(f"预设「{name}」已保存。", 4000)
