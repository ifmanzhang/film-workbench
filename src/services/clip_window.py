"""Resolve a decodable lossless clip without scanning or decoding a whole source."""
from __future__ import annotations

import json
import subprocess

from src.services.subprocess_runner import run_command


def keyframe_window(path, ffprobe, start, duration, *, cancel_cb=None):
    result = run_command([
        ffprobe, "-v", "error", "-select_streams", "v:0", "-read_intervals", f"{start}%+#1",
        "-show_packets", "-show_entries", "packet=pts_time,flags", "-of", "json", path,
    ], timeout=30, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), cancel_cb=cancel_cb)
    if result.returncode:
        raise ValueError("Cannot locate the clip's starting keyframe")
    packets = json.loads(result.stdout).get("packets", [])
    if not packets or "K" not in packets[0].get("flags", ""):
        raise ValueError("No decodable starting keyframe; choose an encoded clip")
    actual = max(0., float(packets[0]["pts_time"]))
    if actual > start + .1 or start - actual > 30:
        raise ValueError("Keyframe is too far from the requested position; choose an encoded clip")
    return actual, duration + start - actual


def verify_first_frame(path, ffprobe, *, stream_index=None, cancel_cb=None):
    result = run_command([
        ffprobe, "-v", "error", "-select_streams", "v:0" if stream_index is None else str(stream_index), "-read_intervals", "%+#128",
        "-show_frames", "-show_entries", "frame=width,height", "-of", "json", str(path),
    ], timeout=30, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), cancel_cb=cancel_cb)
    if result.returncode or not json.loads(result.stdout).get("frames"):
        raise ValueError("Output has no decodable video frame")
