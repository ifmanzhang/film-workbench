"""通过 ffprobe 读取视频元信息（帧率、起始时间、时长）。"""
from __future__ import annotations

import subprocess
import sys
from collections.abc import Callable
from fractions import Fraction
from pathlib import Path

_NO_WINDOW = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0

from .process_runner import CommandCancelled, run_command


def _resolve_ffprobe(ffmpeg: str) -> str:
    parent = Path(ffmpeg).parent if ffmpeg else None
    if parent:
        candidate = parent / "ffprobe.exe"
        if candidate.exists():
            return str(candidate)
        candidate = parent / "ffprobe"
        if candidate.exists():
            return str(candidate)
    return "ffprobe"


def probe_video_info(
    ffmpeg: str,
    video: str,
    cancel_cb: Callable[[], bool] | None = None,
) -> tuple[float, float, float]:
    """返回 (fps, start_time_sec, duration_sec)。失败时回退默认值。"""
    ffprobe = _resolve_ffprobe(ffmpeg)
    try:
        r = run_command(
            [ffprobe, "-v", "quiet", "-select_streams", "v:0",
             "-show_entries", "stream=avg_frame_rate,start_time,duration",
             "-of", "csv=p=0", video],
            text=True, timeout=10, cancel_cb=cancel_cb,
            creationflags=_NO_WINDOW,
        )
        parts = r.stdout.strip().split(",")
        fps_str   = parts[0].strip() if parts else ""
        start_str = parts[1].strip() if len(parts) > 1 else "0"
        dur_str   = parts[2].strip() if len(parts) > 2 else "0"

        fps = float(Fraction(fps_str)) if fps_str and fps_str != "0/0" else 24.0

        def _safe_float(s: str) -> float:
            try:
                return float(s) if s and s != "N/A" else 0.0
            except ValueError:
                return 0.0

        return fps, _safe_float(start_str), _safe_float(dur_str)
    except CommandCancelled:
        raise
    except Exception:
        pass
    return 24.0, 0.0, 0.0


def get_fps_and_start(ffmpeg: str, video: str) -> tuple[float, float]:
    fps, start_t, _ = probe_video_info(ffmpeg, video)
    return fps, start_t


def get_fps(ffmpeg: str, video: str) -> float:
    return probe_video_info(ffmpeg, video)[0]
