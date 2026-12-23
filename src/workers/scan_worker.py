"""后台扫描目录的 QThread。"""
from __future__ import annotations

from PyQt6.QtCore import QThread, pyqtSignal


class ScanWorker(QThread):
    """异步扫描目录或显式文件列表，并通过信号回传进度。"""

    progress = pyqtSignal(int, int, str)  # (current, total, filename)
    finished = pyqtSignal(int)            # 媒体文件数量
    cancelled = pyqtSignal(int)           # 取消前已处理的媒体文件数量
    error    = pyqtSignal(str)

    def __init__(self, source: str | list[str]) -> None:
        super().__init__()
        self._source = source

    def run(self) -> None:
        try:
            from src.core.scanner import scan_directory, scan_files
            if self.isInterruptionRequested():
                self.cancelled.emit(0)
                return
            scan = scan_directory if isinstance(self._source, str) else scan_files
            ids = scan(
                self._source,
                progress_cb=self.progress.emit,
                cancel_cb=self.isInterruptionRequested,
            )
            if self.isInterruptionRequested():
                self.cancelled.emit(len(ids))
            else:
                self.finished.emit(len(ids))
        except Exception as exc:
            self.error.emit(str(exc))
