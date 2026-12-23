"""Shared cache and lazy-difference ownership for panel and dialog previews."""
from PyQt6.QtCore import QObject, pyqtSignal

from src.services.preview_cache import PreviewCache
from src.ui.thread_lifecycle import stop_worker
from src.workers.difference_worker import DifferenceWorker


class PreviewAssets(QObject):
    ready = pyqtSignal(str)
    error = pyqtSignal(str)

    def __init__(self, root, parent):
        super().__init__(parent)
        self.cache = PreviewCache(root)
        self.orig = self.proc = self.diff = ""
        self._worker = None
        self._generation = 0
        self._pending = False

    def is_running(self):
        return self._pending or bool(self._worker and self._worker.isRunning())

    def begin(self):
        if self.is_running():
            raise RuntimeError("Previous difference render has not stopped")
        self.cancel()
        return self.cache.begin()

    def publish(self, orig, proc, diff):
        self.orig, self.proc, self.diff = orig, proc, diff

    def request_difference(self, ffmpeg):
        if self.diff:
            self.ready.emit(self.diff)
            return
        if not self.orig or not self.proc or self.is_running():
            return
        self._pending = True
        generation = self._generation
        worker = DifferenceWorker(ffmpeg, self.orig, self.proc)
        worker.ready.connect(lambda path: self._complete(generation, path, ""))
        worker.error.connect(lambda msg: self._complete(generation, "", msg))
        worker.cancelled.connect(lambda: self._complete(generation, "", "差异计算已取消"))
        self._worker = worker
        worker.start()

    def _complete(self, generation, path, error):
        if generation != self._generation:
            return
        self._pending = False
        if path:
            self.diff = path
            self.ready.emit(path)
        else:
            self.error.emit(error)

    def cancel(self):
        self._generation += 1
        self._pending = False
        self.orig = self.proc = self.diff = ""
        if self._worker and self._worker.isRunning():
            self._worker.cancel()

    def shutdown(self, timeout_ms):
        self.cancel()
        if not stop_worker(self._worker, timeout_ms):
            return False
        try:
            self.cache.close()
        except OSError:
            return False
        return True
