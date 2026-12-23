"""后台检测可用工具链（FFmpeg / mkvmerge / VapourSynth 等）的 QThread。"""
from __future__ import annotations

from PyQt6.QtCore import QThread, pyqtSignal

from src.services.tool_finder import detect_tools
from src.services.capability_cache import capability_signature, read_capabilities, encode_capabilities


class ToolDetectWorker(QThread):
    """异步调用 :func:`detect_tools`，把结果通过 ``done`` 信号回传。"""

    done = pyqtSignal(object)
    cancelled = pyqtSignal()

    def __init__(self, ffmpeg: str, mkvmerge: str, mkvpropedit: str,
                 vspipe: str = "", *, cache_json: str = "", force: bool = False) -> None:
        super().__init__()
        self._ffmpeg = ffmpeg
        self._mkvmerge = mkvmerge
        self._mkvpropedit = mkvpropedit
        self._vspipe = vspipe
        self.cache_json = ""
        self.cache_hit = False
        self._cached = cache_json
        self._force = force

    def run(self) -> None:
        if self.isInterruptionRequested():
            self.cancelled.emit()
            return
        hints = [self._ffmpeg, self._mkvmerge, self._mkvpropedit, self._vspipe]
        try:
            signature = capability_signature(hints)
        except OSError:
            signature = ""
        status = read_capabilities(self._cached, signature) if signature and not self._force else None
        self.cache_hit = status is not None
        if status is None:
            status = self._detect()
        if self.isInterruptionRequested():
            self.cancelled.emit()
            return
        try:
            if signature and signature == capability_signature(hints):
                self.cache_json = self._cached if self.cache_hit else encode_capabilities(status, signature)
        except OSError:
            pass
        self.done.emit(status)

    def _detect(self):
        return detect_tools(
            ffmpeg_hint=self._ffmpeg,
            mkvmerge_hint=self._mkvmerge,
            mkvpropedit_hint=self._mkvpropedit,
            vspipe_hint=self._vspipe,
            test_av1=True,
            test_opencl=True,
            test_vs=True,
            cancel_cb=self.isInterruptionRequested,
        )
