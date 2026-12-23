from __future__ import annotations
import re
import subprocess
import sys
from pathlib import Path

from src.processors.base import BaseProcessor
from src.processors.registry import register, BuildContext

_NO_WINDOW = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0

_FFMPEG_TIME_RE = re.compile(r"out_time_ms=(\d+)")


class Downsample(BaseProcessor):
    """Scale video to a target resolution.

    Pipeline selection:
      - use_gpu_scale=True and NVENC codec → Pipeline 3 (scale_cuda, full GPU)
      - otherwise → Pipeline 2 (CPU Lanczos scale + NVENC or CPU encode)
    """

    video_reencode = True

    def __init__(
        self,
        input_path: str,
        resolution: str = "1920:1080",   # "W:H" or "W:-1"
        codec: str = "hevc_nvenc",
        cq: int = 26,
        use_gpu_scale: bool = True,
        duration_sec: float = 0.0,
        output_path: str = "",
    ) -> None:
        super().__init__()
        self.input_path = input_path
        self.resolution = resolution      # e.g. "1920:1080"
        self.codec = codec
        self.cq = cq
        self.use_gpu_scale = use_gpu_scale
        self.duration_sec = duration_sec
        self.output_path = output_path
        self._duration_us = int(duration_sec * 1_000_000) if duration_sec > 0 else 0

    def _gpu_path(self) -> bool:
        return self.use_gpu_scale and "nvenc" in self.codec

    def build_cmd(self) -> list[str]:
        ffmpeg = self.find_tool("ffmpeg_path", "ffmpeg")
        if self._gpu_path():
            return self._pipeline3(ffmpeg)
        return self._pipeline2(ffmpeg)

    def _pipeline2(self, ffmpeg: str) -> list[str]:
        w, h = self._wh()
        scale = f"scale={w}:{h}:flags=lanczos"
        cmd = [ffmpeg, "-y", "-i", self.input_path,
               "-map", "0", "-map", "-0:d?", "-map_metadata", "0", "-map_chapters", "0",
               "-vf", scale,
               "-c:v:0", self.codec]
        cmd += self._quality_args()
        cmd += ["-c:a", "copy", "-c:s", "copy", "-c:t", "copy",
                "-progress", "pipe:1", self.output_path]
        return cmd

    def _pipeline3(self, ffmpeg: str) -> list[str]:
        w, h = self._wh()
        # scale_cuda keeps frames on GPU
        scale = f"scale_cuda={w}:{h}"
        cmd = [ffmpeg, "-y",
               "-hwaccel", "cuda", "-hwaccel_output_format", "cuda",
               "-i", self.input_path,
               "-map", "0", "-map", "-0:d?", "-map_metadata", "0", "-map_chapters", "0",
               "-vf", scale,
               "-c:v:0", self.codec]
        cmd += self._quality_args()
        cmd += ["-c:a", "copy", "-c:s", "copy", "-c:t", "copy",
                "-progress", "pipe:1", self.output_path]
        return cmd

    def _probe_dims(self) -> tuple[int, int]:
        """Return (width, height) of source video via ffprobe."""
        ffmpeg = self.find_tool("ffmpeg_path", "ffmpeg")
        ffprobe = str(Path(ffmpeg).parent / "ffprobe.exe")
        if not Path(ffprobe).exists():
            ffprobe = "ffprobe"
        try:
            r = subprocess.run(
                [ffprobe, "-v", "quiet", "-select_streams", "v:0",
                 "-show_entries", "stream=width,height",
                 "-of", "csv=p=0", self.input_path],
                capture_output=True, text=True, timeout=10,
                creationflags=_NO_WINDOW,
            )
            parts = r.stdout.strip().split(",")
            if len(parts) >= 2:
                return int(parts[0]), int(parts[1])
        except Exception:
            pass
        return 0, 0

    @staticmethod
    def _ceil_even(x: float) -> int:
        """Round x to the nearest integer, then round UP to even if odd.

        Examples:
          1919.25 → round(1919.25)=1919 (odd) → 1920
          1080.19 → round(1080.19)=1080 (even) → 1080
          1919.75 → round(1919.75)=1920 (even) → 1920
          1918.50 → round(1918.5) =1918 (even) → 1918  (Python banker's rounding)
        """
        n = round(x)
        return n if n % 2 == 0 else n + 1

    def _wh(self) -> tuple[str, str]:
        """Return (w, h) strings for the scale filter.

        If either dimension is -2 (auto), probe the source and calculate
        the correct even-rounded value instead of relying on scale_cuda's -2
        handling, which may round to odd numbers in some FFmpeg builds.
        """
        if getattr(self, "_source_info", None):
            from src.services.processing_plan import target_dimensions, video_stream
            source = video_stream(self._source_info)
            dims = target_dimensions(self.resolution, (source["width"], source["height"]),
                                     self.processing_plan.parameters().get("only_downscale", False))
            return tuple(str(n) for n in dims)
        parts = self.resolution.split(":")
        w_str = parts[0] if len(parts) >= 2 else self.resolution
        h_str = parts[1] if len(parts) >= 2 else "-2"

        if w_str != "-2" and h_str != "-2":
            return w_str, h_str   # both explicit — no calculation needed

        sw, sh = self._probe_dims()
        if sw <= 0 or sh <= 0:
            # Probe failed: pass -2 to FFmpeg and hope for the best
            return w_str, h_str

        if w_str == "-2":
            h = int(h_str)
            w = self._ceil_even(h * sw / sh)
            return str(w), str(h)
        else:   # h_str == "-2"
            w = int(w_str)
            h = self._ceil_even(w * sh / sw)
            return str(w), str(h)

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


@register("downsample")
def _build_downsample(ctx: BuildContext) -> Downsample:
    p = ctx.params
    return Downsample(
        input_path=ctx.input_path,
        resolution=p.get("resolution", "1920:1080"),
        codec=p.get("codec", "hevc_nvenc"),
        cq=p.get("cq", 26),
        use_gpu_scale=p.get("use_gpu_scale", True),
        duration_sec=ctx.duration_sec,
    )
