"""Bounded, cancellable ffprobe queries with stat/tool-keyed metadata caching."""
from __future__ import annotations

import copy
import json
import os
import subprocess
import threading
from collections import OrderedDict
from pathlib import Path

from src.services.subprocess_runner import CommandCancelled, run_command

_CACHE = OrderedDict()
_LOCK = threading.Lock()
_LIMIT = 128


def probe_media(path: str, ffprobe: str, *, cancel_cb=None, cached: bool = True) -> dict:
    if cancel_cb and cancel_cb():
        raise CommandCancelled("Media inspection cancelled")
    source = Path(path)
    stat = source.stat()
    tool = Path(ffprobe)
    stamp = tool.stat().st_mtime_ns if tool.is_file() else 0
    key = (str(source.resolve()), stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns, ffprobe, stamp)
    if cached:
        with _LOCK:
            if key in _CACHE:
                _CACHE.move_to_end(key)
                return copy.deepcopy(_CACHE[key])
    result = run_command([ffprobe, "-v", "error", "-show_streams", "-show_format", "-show_chapters",
                          "-of", "json", path], timeout=30, cancel_cb=cancel_cb,
                         creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
    if result.returncode:
        raise ValueError(result.stderr.decode("utf-8", "replace")[-2000:])
    info = json.loads(result.stdout)
    if not info.get("streams"):
        raise ValueError("Media contains no readable streams")
    from src.services.processing_plan import bit_depth, video_stream
    video = video_stream(info)
    if video and (bit_depth(video) > 8 or video.get("color_transfer") in {"smpte2084", "arib-std-b67"}):
        # Static and HDR10+ SEI may exist only on decoded frames. Bound this
        # inspection to 32 packets; it is not a full-stream metadata audit.
        frames = run_command([ffprobe, "-v", "error", "-select_streams", "v:0",
                              "-read_intervals", "%+#32", "-show_frames", "-show_entries",
                              "frame=side_data_list", "-of", "json", path], timeout=30,
                             cancel_cb=cancel_cb,
                             creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
        if frames.returncode:
            raise ValueError("Could not inspect HDR frame metadata")
        sides = video.setdefault("side_data_list", [])
        for frame in json.loads(frames.stdout).get("frames", []):
            for side in frame.get("side_data_list", []):
                name = side.get("side_data_type", "")
                if any(x in name for x in ("Mastering", "Content light", "2094", "HDR10+", "DOVI")) and side not in sides:
                    sides.append(side)
    if cached:
        with _LOCK:
            _CACHE[key] = copy.deepcopy(info)
            while len(_CACHE) > _LIMIT:
                _CACHE.popitem(last=False)
    return info


def ffprobe_for(ffmpeg: str) -> str:
    path = Path(ffmpeg).with_name("ffprobe.exe" if os.name == "nt" else "ffprobe")
    return str(path) if path.is_file() else "ffprobe"
