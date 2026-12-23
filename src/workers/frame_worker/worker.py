"""前/后预览帧抽取 QThread 调度器。

把以前糅在 ``_FrameWorker`` 类里的逻辑拆开后，这里只负责：
1. 接收主线程传入的参数；
2. 在 ``run()`` 里按顺序调用 ffmpeg_extract / vs_extract / subtitle 模块；
3. 把结果以信号方式回传给 UI。
"""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from PyQt6.QtCore import QThread, pyqtSignal

from .ffmpeg_extract import (
    extract_single_frame,
    extract_with_encoder,
    make_diff,
)
from .vs_extract import extract_via_vs
from .subtitle import overlay_subtitle_on_image
from .process_runner import CommandCancelled
from src.services.preview_cache import check_frame_bytes
from src.services.resource_budget import RESOURCE_BUDGET, ResourceCancelled, picture_resources


class FrameWorker(QThread):
    """异步抽取一对 before/after 预览帧 + diff 图。"""

    finished = pyqtSignal(str, str, str)   # orig, proc, diff
    error    = pyqtSignal(str)
    cancelled = pyqtSignal()

    def __init__(self, ffmpeg: str, video: str, time_sec: float,
                 tmp_dir: str, filter_str: str = "",
                 vs_params: dict | None = None,
                 encoder_params: dict | None = None,
                 subtitle_filter: str = "",
                 render_seq: int = 0, processing_request: dict | None = None,
                 preview_mode: str = "quick", lazy_diff: bool = False) -> None:
        super().__init__()
        self._ffmpeg          = ffmpeg
        self._video           = video
        self._time_sec        = time_sec
        self._tmp_dir         = tmp_dir
        self._filter          = filter_str
        self._vs              = vs_params
        self._encoder         = encoder_params
        self._subtitle_filter = subtitle_filter
        self._render_seq      = render_seq
        self._processing_request = processing_request
        self._preview_mode = preview_mode
        self._lazy_diff = lazy_diff
        self._processor = None

    def run(self) -> None:
        output_dir = self._tmp_dir
        seq      = self._render_seq
        orig     = os.path.join(self._tmp_dir, f"orig_{seq}.png")
        denoised = os.path.join(self._tmp_dir, f"proc_{seq}.png")
        diff     = os.path.join(self._tmp_dir, f"diff_{seq}.png")

        lease = None
        result = None
        try:
            if self.isInterruptionRequested():
                raise CommandCancelled("预览已取消")
            if self._preview_mode == "encoded" and self._processing_request:
                params = self._processing_request["params"]
            else:
                params = {"codec": (self._encoder or {}).get("codec", ""),
                          "algo": (self._vs or {}).get("method", "")}
                if "opencl" in self._filter:
                    params["algo"] = "nlmeans_opencl"
            lease = RESOURCE_BUDGET.acquire_preview(picture_resources(params), self.isInterruptionRequested)
            with TemporaryDirectory(prefix="scratch_", dir=output_dir) as scratch:
                self._tmp_dir = scratch
                result = self._render(orig, denoised, diff)
                check_frame_bytes(result)
                if self.isInterruptionRequested():
                    raise CommandCancelled("预览已取消")
        except (CommandCancelled, ResourceCancelled):
            result = None
            self.cancelled.emit()
        except subprocess.TimeoutExpired as e:
            result = None
            self.error.emit(f"FFmpeg 调用超时（{e.timeout:.0f} 秒）。")
        except Exception as e:
            result = None
            if self.isInterruptionRequested():
                self.cancelled.emit()
            else:
                self.error.emit(str(e))
        finally:
            self._tmp_dir = output_dir
            if lease is not None:
                lease.release()
            if result is None:
                for path in (orig, denoised, diff):
                    try:
                        Path(path).unlink(missing_ok=True)
                    except OSError:
                        pass
        if result is not None:
            self.finished.emit(*result)

    def _render(self, orig, denoised, diff):
        plan = info = None
        if self._processing_request:
            from .encoded import inspect_request
            plan, info = inspect_request(self)
            if self._preview_mode == "quick" and plan.parameters().get("mode") == "hard":
                from src.services.subtitle_timing import timing_for_track, retime_subtitle
                params = plan.parameters()
                if params.get("tracks"):
                    timing = timing_for_track(params, params["tracks"][0])
                    from src.services.file_fingerprint import ensure_auxiliary_sources_unchanged
                    ensure_auxiliary_sources_unchanged(params)
                    source = params["tracks"][0]["path"]
                    target = Path(self._tmp_dir) / ("retimed" + Path(source).suffix.lower())
                    prepared = retime_subtitle(source, target, timing, params["tracks"][0].get("encoding", "auto"))
                    self._filter = f"subtitles=filename='{Path(prepared).as_posix()}'"
        if self._preview_mode == "encoded" and plan:
            from .encoded import render_encoded
            render_encoded(self, orig, denoised, plan, info)
            ok, err = True, ""
        elif self._vs:
            # VS overwrites the fallback at the exact same frame as processing.
            extract_single_frame(self._ffmpeg, self._video, self._time_sec,
                                 orig, "", self._tmp_dir,
                                 cancel_cb=self.isInterruptionRequested)
            ok, err = extract_via_vs(
                self._ffmpeg, self._video, self._time_sec,
                self._tmp_dir, self._vs, orig, denoised,
                cancel_cb=self.isInterruptionRequested)
        else:
            ok, err = extract_single_frame(
                self._ffmpeg, self._video, self._time_sec,
                orig, "", self._tmp_dir,
                cancel_cb=self.isInterruptionRequested)
            if not ok:
                raise RuntimeError(f"提取原始帧失败。\n{err}")
            if self._encoder:
                ok, err = extract_with_encoder(
                    self._ffmpeg, self._video, self._time_sec,
                    self._tmp_dir, self._render_seq, self._encoder,
                    denoised, self._filter,
                    cancel_cb=self.isInterruptionRequested)
            elif self._filter:
                ok, err = extract_single_frame(
                    self._ffmpeg, self._video, self._time_sec,
                    denoised, self._filter, self._tmp_dir,
                    cancel_cb=self.isInterruptionRequested)
            else:
                shutil.copy2(orig, denoised)
                ok, err = True, ""

        if not ok:
            raise RuntimeError(f"处理帧失败。\n{err}")

        # VS previews need a separate subtitle overlay.
        if self._subtitle_filter and self._preview_mode != "encoded" and Path(denoised).exists():
            ok, err = overlay_subtitle_on_image(
                self._ffmpeg, denoised, self._subtitle_filter,
                denoised, self._tmp_dir, self._time_sec,
                cancel_cb=self.isInterruptionRequested)
            if not ok:
                raise RuntimeError(f"字幕叠加失败。\n{err}")

        if Path(denoised).exists() and not self._lazy_diff:
            make_diff(self._ffmpeg, orig, denoised, diff,
                      cancel_cb=self.isInterruptionRequested)

        diff_out = diff if Path(diff).exists() else ""
        return orig, denoised, diff_out

    def cancel(self) -> None:
        self.requestInterruption()
        processor = self._processor
        if processor:
            processor.cancel()
