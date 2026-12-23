"""Cancellable difference rendering, requested only when the view is opened."""
from pathlib import Path

from PyQt6.QtCore import QThread, pyqtSignal

from src.services.preview_cache import check_frame_bytes
from src.services.resource_budget import RESOURCE_BUDGET, ResourceCancelled
from src.workers.frame_worker.ffmpeg_extract import make_diff
from src.workers.frame_worker.process_runner import CommandCancelled


class DifferenceWorker(QThread):
    ready = pyqtSignal(str)
    error = pyqtSignal(str)
    cancelled = pyqtSignal()

    def __init__(self, ffmpeg, orig, proc):
        super().__init__()
        self.ffmpeg, self.orig, self.proc = ffmpeg, orig, proc
        self.output = str(Path(proc).with_name("difference.png"))

    def cancel(self):
        self.requestInterruption()

    def run(self):
        lease = None
        success = False
        try:
            lease = RESOURCE_BUDGET.acquire_preview({"cpu"}, self.isInterruptionRequested)
            make_diff(self.ffmpeg, self.orig, self.proc, self.output,
                      cancel_cb=self.isInterruptionRequested)
            if self.isInterruptionRequested():
                raise CommandCancelled("Preview cancelled")
            if not Path(self.output).is_file():
                raise RuntimeError("Difference rendering produced no frame")
            check_frame_bytes((self.orig, self.proc, self.output))
            success = True
        except (CommandCancelled, ResourceCancelled):
            self.cancelled.emit()
        except Exception as exc:
            self.error.emit(str(exc))
        finally:
            if lease is not None:
                lease.release()
            if not success:
                try:
                    Path(self.output).unlink(missing_ok=True)
                except OSError:
                    pass
        if success:
            self.ready.emit(self.output)
