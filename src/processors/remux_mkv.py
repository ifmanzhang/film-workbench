from __future__ import annotations
import re
from pathlib import Path

from src.processors.base import BaseProcessor
from src.processors.registry import register, BuildContext

_MKV_PROGRESS_RE = re.compile(r"#GUI#progress\s+(\d+)%")
_FFMPEG_TIME_RE = re.compile(r"out_time_ms=(\d+)")


class RemuxMkv(BaseProcessor):
    """Remux any supported container to MKV using mkvmerge (no re-encode).

    When preview_start >= 0, falls back to ffmpeg -c copy for seek support
    (mkvmerge does not accept -ss/-t).
    """

    def __init__(
        self,
        input_path: str,
        output_path: str = "",
        extra_args: list[str] | None = None,
        duration_sec: float = 0.0,
    ) -> None:
        super().__init__()
        self.input_path = input_path
        self.output_path = output_path  # set by JobWorker if empty
        self.extra_args = extra_args or []
        self.duration_sec = duration_sec

    def build_cmd(self) -> list[str]:
        if self.preview_start >= 0 or Path(self.input_path).suffix.lower() in {
            ".wmv", ".asf", ".mov", ".m2ts", ".ts",
        }:
            # FFmpeg supports ASF and preserves MOV/TS tracks that mkvmerge
            # may not recognize. Container-specific data tracks cannot go in MKV.
            ffmpeg = self.find_tool("ffmpeg_path", "ffmpeg")
            cmd = [
                ffmpeg, "-y",
                "-i", self.input_path,
                "-map", "0", "-map", "-0:d?", "-map_metadata", "0",
                "-map_chapters", "-1" if "--no-chapters" in self.extra_args else "0",
            ]
            if "--no-subtitles" in self.extra_args:
                cmd += ["-map", "-0:s?"]
            if "--no-attachments" in self.extra_args:
                cmd += ["-map", "-0:t?"]
            return cmd + ["-c", "copy", "-progress", "pipe:1", self.output_path]
        mkvmerge = self.find_tool("mkvmerge_path", "mkvmerge")
        cmd = [
            mkvmerge,
            "--gui-mode",
            "-o", self.output_path,
        ]
        cmd.extend(self.extra_args)
        cmd.append(self.input_path)
        return cmd

    def _parse_progress(self, line: str) -> float | None:
        m = _MKV_PROGRESS_RE.search(line)
        if m:
            return float(m.group(1))
        # ffmpeg progress (preview mode)
        m2 = _FFMPEG_TIME_RE.search(line)
        if m2 and self.duration_sec > 0:
            dur = (self.preview_duration if self.preview_start >= 0
                   else self.duration_sec) * 1_000_000
            return min(int(m2.group(1)) / dur * 100, 100.0)
        return None


@register("remux")
def _build_remux(ctx: BuildContext) -> RemuxMkv:
    extra: list[str] = []
    p = ctx.params
    if not p.get("keep_subtitles", True):
        extra.append("--no-subtitles")
    if not p.get("keep_attachments", True):
        extra.append("--no-attachments")
    if not p.get("keep_chapters", True):
        extra.append("--no-chapters")
    return RemuxMkv(ctx.input_path, extra_args=extra,
                    duration_sec=ctx.duration_sec)
