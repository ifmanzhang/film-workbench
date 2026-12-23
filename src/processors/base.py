from __future__ import annotations
import json
import subprocess
import sys
from abc import ABC, abstractmethod
from contextlib import closing
from pathlib import Path
from typing import Callable

from src.services.subprocess_runner import terminate_and_wait

_NO_WINDOW = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0


class ProcessorCancelled(RuntimeError):
    """Raised when a processor is cancelled by the user."""


class BaseProcessor(ABC):
    """Abstract base for all processing operations."""

    # "file": processor writes a media output file and JobWorker validates it.
    # "in_place": processor modifies the input file directly and skips output validation.
    # "no_visual_output": processor succeeds without a user-visible media output file.
    output_mode = "file"
    video_reencode = False

    def __init__(self) -> None:
        self._proc: subprocess.Popen | None = None
        self._cancelled = False
        # Preview: set preview_start >= 0 to render a short clip
        self.preview_start: float = -1.0
        self.preview_duration: float = 30.0
        self.preview_seek_mode: str = "fast"   # "fast" | "accurate"

    @abstractmethod
    def build_cmd(self) -> list[str]:
        """Return the subprocess argument list (never shell=True)."""
        ...

    def apply_preview(self, cmd: list[str]) -> list[str]:
        """Inject -ss / -t into an FFmpeg command for preview rendering.

        "fast"     mode: -ss before -i (fast seek, ±1s accurate)
        "accurate" mode: -ss after -i  (frame-accurate, slower)

        Finds the first -i flag and inserts around it. No-op if preview_start < 0
        or if no -i flag is found (e.g. mkvmerge commands).
        """
        if self.preview_start < 0:
            return cmd
        try:
            i_idx = cmd.index("-i")
        except ValueError:
            return cmd  # not an ffmpeg command

        ss = ["-ss", str(getattr(self, "_clip_start", self.preview_start))]
        t = ["-t", str(getattr(self, "_clip_duration", self.preview_duration))]
        result = list(cmd)
        if self.preview_seek_mode == "fast" or hasattr(self, "_clip_start"):
            # insert -ss before -i, -t after -i <path>
            result[i_idx:i_idx] = ss          # before -i
            path_idx = result.index("-i") + 2  # skip -i and the path
            result[path_idx:path_idx] = t
        else:
            # insert -ss -t after -i <path>
            path_idx = i_idx + 2
            result[path_idx:path_idx] = ss + t
        return result

    def run(
        self,
        progress_cb: Callable[[float], None] | None = None,
        log_cb: Callable[[str], None] | None = None,
    ) -> None:
        """Execute the command, calling progress_cb(0-100) and log_cb(line)."""
        self._raise_if_cancelled()
        from .planned import prepare, colour_command, track_flags_command
        prepare(self)
        plan = getattr(self, "processing_plan", None)
        from src.services.processing_plan import video_stream
        if (self.preview_start >= 0 and plan and not plan.reencode and plan.output_mode == "file"
                and video_stream(getattr(self, "_source_info", {}))):
            from src.services.clip_window import keyframe_window
            from src.services.media_probe import ffprobe_for
            self._clip_start, self._clip_duration = keyframe_window(
                self.input_path, ffprobe_for(self.find_tool("ffmpeg_path", "ffmpeg")),
                self.preview_start, self.preview_duration, cancel_cb=lambda: self._cancelled)
            if log_cb:
                log_cb(f"Lossless clip aligned to keyframe: {self._clip_start:.3f}s, {self._clip_duration:.3f}s")
        cmd = track_flags_command(self, colour_command(self, self.apply_preview(self.build_cmd())))
        handled = False
        if self.video_reencode:
            from .dolby_vision import preserve_dolby_vision
            handled = preserve_dolby_vision(self, cmd, progress_cb, log_cb)
        if not handled:
            self._run_command(cmd, progress_cb, log_cb)
        if self.output_mode == "file":
            from .planned import finalize_clip
            finalize_clip(self)

    def _run_command(self, cmd, progress_cb=None, log_cb=None) -> None:
        """Execute one command, including cancellation and progress reporting."""
        if log_cb:
            log_cb("CMD: " + json.dumps(cmd, ensure_ascii=False))

        self._raise_if_cancelled()
        self._proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=_NO_WINDOW,
        )
        proc = self._proc
        try:
            self._raise_if_cancelled()
            for line in proc.stdout:
                line = line.rstrip("\n")
                if log_cb:
                    log_cb(line)
                if progress_cb:
                    pct = self._parse_progress(line)
                    if pct is not None:
                        progress_cb(pct)
                self._raise_if_cancelled()
            proc.wait()
            rc = proc.returncode
        except Exception:
            self._raise_if_cancelled()
            raise
        finally:
            terminate_and_wait(proc)
            proc.stdout.close()
            self._proc = None

        if self._cancelled:
            raise ProcessorCancelled("已取消")
        if rc not in (0, None):
            raise RuntimeError(f"命令退出码 {rc}")

    def cancel(self) -> None:
        self._cancelled = True
        proc = self._proc
        if proc and proc.poll() is None:
            try:
                proc.terminate()
            except OSError:
                pass

    def _raise_if_cancelled(self) -> None:
        if self._cancelled:
            raise ProcessorCancelled("已取消")

    def _parse_progress(self, line: str) -> float | None:
        """Override in subclass to extract progress percentage from output lines."""
        return None

    def on_success(self, conn, job_row) -> None:
        """Optional DB synchronization hook after a successful processor run."""
        return None

    def cleanup(self) -> None:
        """Release temporary resources after any job outcome."""
        return None

    @staticmethod
    def find_tool(setting_key: str, fallback_name: str) -> str:
        """Get tool path from app_settings, falling back to PATH lookup."""
        import shutil
        from src.core.database import get_connection, get_setting
        try:
            with closing(get_connection()) as conn:
                path = get_setting(conn, setting_key) or ""
        except Exception:
            path = ""
        if path and Path(path).is_file():
            return path
        found = shutil.which(fallback_name)
        return found or fallback_name
