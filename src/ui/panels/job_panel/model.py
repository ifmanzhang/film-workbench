"""任务队列表格模型与共享常量。"""
from __future__ import annotations

from pathlib import Path

from PyQt6.QtCore import Qt, QModelIndex
from src.ui.keyed_table_model import KeyedTableModel
from src.ui.operation_labels import OP_ZH


COLS = ["操作", "文件", "进度", "状态", "输出", ""]
COL_OP      = 0
COL_FILE    = 1
COL_PROG    = 2
COL_STATUS  = 3
COL_OUT     = 4
COL_ACTIONS = 5   # 行尾的"开始/取消/删除"按钮

STATUS_ZH = {
    "pending":   "等待中",
    "running":   "处理中",
    "done":      "完成",
    "error":     "错误",
    "cancelled": "已取消",
    "cancelling": "移除中",
}

STATUS_COLOR = {
    "pending":   "#888888",
    "running":   "#4a9eff",
    "done":      "#4caf50",
    "error":     "#f44336",
    "cancelled": "#888888",
    "cancelling": "#e4a84b",
}

def row_actions(status: str, *, paused: bool = False, retried: bool = False) -> list[tuple[str, str, str]]:
    """根据状态返回行尾应展示的动作按钮: (key, label, color)。"""
    if status == "pending":
        if paused:
            return [("delete", "删除", "#888888")]
        return [("start", "开始", "#4a9eff"), ("delete", "删除", "#888888")]
    if status == "running":
        return [("cancel", "✕ 取消", "#f44336")]
    if status == "cancelling":
        return []
    if status in {"error", "cancelled"}:
        if retried:
            return [("delete", "删除", "#888888")]
        return [("retry", "重试", "#4a9eff"), ("delete", "删除", "#888888")]
    return [("delete", "删除", "#888888")]


class JobModel(KeyedTableModel):
    """处理任务表的轻量模型。每行存为 dict，便于增量更新。"""

    def __init__(self) -> None:
        super().__init__()
        self.is_paused = False

    def set_paused(self, paused: bool) -> None:
        self.is_paused = paused
        if self._rows:
            self.dataChanged.emit(self.index(0, COL_ACTIONS), self.index(len(self._rows) - 1, COL_ACTIONS))

    def update_row(self, job_id: int, progress: float | None = None,
                   status: str | None = None, output_path: str | None = None) -> None:
        i = self._index_by_id.get(job_id)
        if i is None:
            return
        row = self._rows[i]
        changes = {key: value for key, value in (("progress", progress), ("status", status), ("output_path", output_path))
                   if value is not None and row.get(key) != value}
        if changes:
            row.update(changes)
            if set(changes) == {"progress"}:
                self.dataChanged.emit(self.index(i, COL_PROG), self.index(i, COL_PROG))
            else:
                self.dataChanged.emit(self.index(i, 0), self.index(i, len(COLS) - 1))

    def columnCount(self, parent=QModelIndex()) -> int:
        return len(COLS)

    def headerData(self, section: int, orientation, role=Qt.ItemDataRole.DisplayRole):
        if role == Qt.ItemDataRole.DisplayRole and orientation == Qt.Orientation.Horizontal:
            return COLS[section]
        return None

    def data(self, index: QModelIndex, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        row = self._rows[index.row()]
        col = index.column()
        status = row.get("status", "pending")

        if role == Qt.ItemDataRole.DisplayRole:
            if col == COL_OP:
                return OP_ZH.get(row.get("operation", ""), row.get("operation", ""))
            if col == COL_FILE:
                path = row.get("file_path", "")
                return Path(path).name if path else "—"
            if col == COL_PROG:
                return f"{int(row.get('progress', 0))}%"
            if col == COL_STATUS:
                return STATUS_ZH.get(status, status)
            if col == COL_OUT:
                out = row.get("output_path") or ""
                return Path(out).name if out else "—"
            if col == COL_ACTIONS:
                return ""

        if role == Qt.ItemDataRole.UserRole:
            if col == COL_PROG:
                return row.get("progress", 0)
            return row.get("id")

        if role == Qt.ItemDataRole.UserRole + 1:
            return status
        if role == Qt.ItemDataRole.UserRole + 2:
            return bool(row.get("has_retry"))

        if role == Qt.ItemDataRole.ToolTipRole:
            if col == COL_ACTIONS and status in {"error", "cancelled"}:
                return "重试会创建新任务，原任务记录保留。"
            if col == COL_FILE:
                return row.get("file_path") or ""
            if col == COL_OUT:
                return row.get("output_path") or ""

        return None

    def job_id_at(self, row: int) -> int | None:
        if 0 <= row < len(self._rows):
            return self._rows[row].get("id")
        return None

    def status_at(self, row: int) -> str:
        if 0 <= row < len(self._rows):
            return self._rows[row].get("status", "")
        return ""

    def counts(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for r in self._rows:
            s = r.get("status", "pending")
            counts[s] = counts.get(s, 0) + 1
        return counts
