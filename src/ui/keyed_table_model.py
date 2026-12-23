"""Incremental flat rows shared by the media library and job queue."""
from PyQt6.QtCore import QAbstractTableModel, QModelIndex


class KeyedTableModel(QAbstractTableModel):
    def __init__(self):
        super().__init__()
        self._rows = []
        self._index_by_id = {}

    def _reindex(self):
        self._index_by_id = {row["id"]: index for index, row in enumerate(self._rows)}

    def load(self, rows):
        rows = [dict(row) for row in rows]
        wanted = {row["id"] for row in rows}
        if len(wanted) != len(rows):
            raise ValueError("Duplicate row IDs")
        self.remove_if(lambda row: row["id"] not in wanted)
        target = 0
        while target < len(rows):
            row = rows[target]
            current = self._index_by_id.get(row["id"])
            if current is None:
                end = target + 1
                while end < len(rows) and rows[end]["id"] not in self._index_by_id:
                    end += 1
                self.beginInsertRows(QModelIndex(), target, end - 1)
                self._rows[target:target] = rows[target:end]
                self._reindex()
                self.endInsertRows()
                target = end
                continue
            if current != target:
                self.beginMoveRows(QModelIndex(), current, current, QModelIndex(), target if target < current else target + 1)
                self._rows.insert(target, self._rows.pop(current))
                self._reindex()
                self.endMoveRows()
            if self._rows[target] != row:
                self._rows[target] = row
                self.dataChanged.emit(self.index(target, 0), self.index(target, self.columnCount() - 1))
            target += 1

    def remove_if(self, predicate):
        end = len(self._rows) - 1
        while end >= 0:
            if not predicate(self._rows[end]):
                end -= 1
                continue
            start = end
            while start > 0 and predicate(self._rows[start - 1]):
                start -= 1
            self.beginRemoveRows(QModelIndex(), start, end)
            del self._rows[start:end + 1]
            self._reindex()
            self.endRemoveRows()
            end = start - 1

    def insert_top(self, row):
        if row["id"] in self._index_by_id:
            return
        self.beginInsertRows(QModelIndex(), 0, 0)
        self._rows.insert(0, dict(row))
        self._reindex()
        self.endInsertRows()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self._rows)
