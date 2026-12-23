from __future__ import annotations
import re
from pathlib import Path

from src.processors.base import BaseProcessor
from src.processors.registry import register, BuildContext

_FFMPEG_TIME_RE = re.compile(r"out_time_ms=(\d+)")


class Transcode(BaseProcessor):
    """Transcode video to H.265 or AV1 using NVENC (GPU) or CPU fallback.

    Pipeline selection:
      - Pipeline 3 (pure GPU): hwaccel cuda + scale_cuda, no CPU filters
      - Pipeline 2 (CPU filters + NVENC): used when denoise_filter is set
        or GPU scale not requested; hwdec frame stays in CPU memory.
    """

    video_reencode = True

    def __init__(
        self,
        input_path: str,
        codec: str = "hevc_nvenc",
        cq: int = 26,
        duration_sec: float = 0.0,
        denoise_filter: str = "",
        extra_vf: str = "",
        output_path: str = "",
    ) -> None:
        super().__init__()
        self.input_path = input_path
        self.codec = codec
        self.cq = cq
        self.duration_sec = duration_sec
        self.denoise_filter = denoise_filter  # e.g. "hqdn3d=4:3:6:4.5"
        self.extra_vf = extra_vf              # additional CPU filters
        self.output_path = output_path
        self._duration_us = int(duration_sec * 1_000_000) if duration_sec > 0 else 0

    # True when we can stay fully on GPU (no CPU filters at all)
    def _use_gpu_pipeline(self) -> bool:
        return (
            "nvenc" in self.codec
            and not self.denoise_filter
            and not self.extra_vf
        )

    def build_cmd(self) -> list[str]:
        ffmpeg = self.find_tool("ffmpeg_path", "ffmpeg")

        if self._use_gpu_pipeline():
            return self._pipeline3(ffmpeg)
        return self._pipeline2(ffmpeg)

    def _pipeline2(self, ffmpeg: str) -> list[str]:
        """CPU decode → CPU filters → NVENC encode (or full CPU if no NVENC)."""
        vf_parts = []
        if self.denoise_filter:
            vf_parts.append(self.denoise_filter)
        if self.extra_vf:
            vf_parts.append(self.extra_vf)

        cmd = [ffmpeg, "-y", "-i", self.input_path,
               "-map", "0", "-map", "-0:d?", "-map_metadata", "0", "-map_chapters", "0"]
        if vf_parts:
            cmd += ["-vf", ",".join(vf_parts)]
        cmd += ["-c:v:0", self.codec]
        cmd += self._quality_args()
        cmd += ["-c:a", "copy", "-c:s", "copy", "-c:t", "copy",
                "-progress", "pipe:1", self.output_path]
        return cmd

    def _pipeline3(self, ffmpeg: str) -> list[str]:
        """Full GPU pipeline: cuda hwaccel + no CPU filters."""
        cmd = [
            ffmpeg, "-y",
            "-hwaccel", "cuda", "-hwaccel_output_format", "cuda",
            "-i", self.input_path,
            "-map", "0", "-map", "-0:d?", "-map_metadata", "0", "-map_chapters", "0",
            "-c:v:0", self.codec,
        ]
        cmd += self._quality_args()
        cmd += ["-c:a", "copy", "-c:s", "copy", "-c:t", "copy",
                "-progress", "pipe:1", self.output_path]
        return cmd

    def _quality_args(self) -> list[str]:
        from src.services.processing_plan import quality_args
        return quality_args(self.codec, self.cq)

    def _parse_progress(self, line: str) -> float | None:
        m = _FFMPEG_TIME_RE.search(line)
        if m:
            dur_us = (
                self.preview_duration * 1_000_000
                if self.preview_start >= 0
                else self._duration_us
            )
            if dur_us > 0:
                return min(int(m.group(1)) / dur_us * 100, 100.0)
        return None


@register("transcode")
def _build_transcode(ctx: BuildContext) -> Transcode:
    p = ctx.params
    return Transcode(
        input_path=ctx.input_path,
        codec=p.get("codec", "hevc_nvenc"),
        cq=p.get("cq", 26),
        duration_sec=ctx.duration_sec,
    )
