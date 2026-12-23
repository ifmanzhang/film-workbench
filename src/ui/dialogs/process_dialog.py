"""Public dialog adapter for the shared process editor."""
from PyQt6.QtCore import pyqtSignal
from PyQt6.QtWidgets import QDialog

from src.ui.process_editor import ProcessEditorMixin
from src.workers.frame_worker import FrameWorker as _FrameWorker


class ProcessDialog(ProcessEditorMixin, QDialog):
    preset_saved = pyqtSignal(str)
    parameters_changed = pyqtSignal()

    def _create_frame_worker(self, *args, **kwargs):
        return _FrameWorker(*args, **kwargs)
