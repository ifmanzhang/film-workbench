from __future__ import annotations
from src.processors.transcode import Transcode

# hqdn3d=luma_spatial:chroma_spatial:luma_tmp:chroma_tmp
HQDN3D_PRESETS: dict[str, str] = {
    "light":  "hqdn3d=2:1.5:3:2.5",
    "medium": "hqdn3d=4:3:6:4.5",
    "heavy":  "hqdn3d=8:6:12:9",
}

NLMEANS_PRESET = "format=yuv420p,nlmeans=s=1.0:r=15:p=7"

# FFmpeg native BM3D  (format=yuv420p mandatory: bm3d only accepts 8-bit planar)
# bm3d_basic  — single-pass, -vf compatible
# bm3d_final  — dual-pass (basic→reference→final), requires -filter_complex
def bm3d_basic_filter(sigma: float = 3, block: int = 8, bstep: int = 4) -> str:
    return f"format=yuv420p,bm3d=sigma={sigma}:block={block}:bstep={bstep}"


def bm3d_final_fc(sigma: float = 3, block: int = 8, bstep: int = 4) -> str:
    """filter_complex string for dual-pass BM3D, ending at [_vout]."""
    return (
        f"split[_a][_b],"
        f"[_a]format=yuv420p[_af],[_af]bm3d=sigma={sigma}:block={block}:bstep={bstep}[_e],"
        f"[_b]format=yuv420p[_bf],[_bf][_e]bm3d=sigma={sigma}:block={block}:bstep={bstep}:estim=final:ref=1[_vout]"
    )


def nlmeans_opencl_params(params: dict | None = None) -> str:
    """Serialize supported options; OpenCL shares one strength across planes."""
    values = params or {}
    defaults = {"s": 1.0, "p": 7, "pc": 7, "r": 15, "rc": 15}
    return ":".join(f"{key}={values.get(key, value)}" for key, value in defaults.items())


# nlmeans via OpenCL — needs -init_hw_device/-filter_hw_device flags
NLMEANS_OPENCL_VF = (
    "format=yuv420p,hwupload,nlmeans_opencl=s=1.0:p=7:r=15,hwdownload,format=yuv420p"
)

# Default filter strings (used by FFMPEG_DENOISE_PRESETS for logging / tool_status)
FFMPEG_DENOISE_PRESETS: dict[str, str] = {
    **HQDN3D_PRESETS,
    "nlmeans":      NLMEANS_PRESET,
    "bm3d_basic":   bm3d_basic_filter(),
    "bm3d_final":   bm3d_final_fc(),
    "nlmeans_opencl": NLMEANS_OPENCL_VF,
}


class Denoise(Transcode):
    """Apply FFmpeg denoising filter then encode via NVENC or CPU.

    Preset routing:
      nlmeans_opencl → _build_opencl_cmd()   (OpenCL device flags before -i)
      bm3d_final     → _build_bm3d_final_cmd()  (-filter_complex for dual-pass)
      everything else → Transcode._pipeline2()   (-vf chain)

    For bm3d_basic / bm3d_final pass method_params = {"sigma": …, "block": …, "bstep": …}.
    """

    def __init__(
        self,
        input_path: str,
        preset: str = "medium",
        codec: str = "hevc_nvenc",
        cq: int = 26,
        duration_sec: float = 0.0,
        output_path: str = "",
        method_params: dict | None = None,
    ) -> None:
        self.preset = preset
        self._mp = method_params or {}

        if preset == "nlmeans_opencl":
            denoise_filter = ""   # handled in _build_opencl_cmd
        elif preset == "bm3d_final":
            denoise_filter = ""   # handled in _build_bm3d_final_cmd
        elif preset == "bm3d_basic":
            denoise_filter = bm3d_basic_filter(
                sigma=self._mp.get("sigma", 3),
                block=self._mp.get("block", 8),
                bstep=self._mp.get("bstep", 4),
            )
        else:
            denoise_filter = FFMPEG_DENOISE_PRESETS.get(preset, HQDN3D_PRESETS["medium"])

        super().__init__(
            input_path=input_path,
            codec=codec,
            cq=cq,
            duration_sec=duration_sec,
            denoise_filter=denoise_filter,
            output_path=output_path,
        )

    def build_cmd(self) -> list[str]:
        if self.preset == "nlmeans_opencl":
            return self._build_opencl_cmd()
        if self.preset == "bm3d_final":
            return self._build_bm3d_final_cmd()
        return super().build_cmd()

    # ── nlmeans_opencl ───────────────────────────────────────────────────────

    def _build_opencl_cmd(self) -> list[str]:
        ffmpeg = self.find_tool("ffmpeg_path", "ffmpeg")
        vf = NLMEANS_OPENCL_VF
        if self._mp:
            vf = (
                f"format=yuv420p,hwupload,"
                f"nlmeans_opencl={nlmeans_opencl_params(self._mp)},"
                f"hwdownload,format=yuv420p"
            )
        cmd = [
            ffmpeg, "-y",
            "-init_hw_device", "opencl=ocl:0.0",
            "-filter_hw_device", "ocl",
            "-i", self.input_path,
            "-map", "0", "-map", "-0:d?", "-map_metadata", "0", "-map_chapters", "0",
            "-vf", vf,
            "-c:v:0", self.codec,
        ]
        cmd += self._quality_args()
        cmd += ["-c:a", "copy", "-c:s", "copy", "-c:t", "copy",
                "-progress", "pipe:1", self.output_path]
        return cmd

    # ── bm3d_final (dual-pass, filter_complex) ───────────────────────────────

    def _build_bm3d_final_cmd(self) -> list[str]:
        ffmpeg = self.find_tool("ffmpeg_path", "ffmpeg")
        sigma = self._mp.get("sigma", 3)
        block = self._mp.get("block", 8)
        bstep = self._mp.get("bstep", 4)
        fc = bm3d_final_fc(sigma=sigma, block=block, bstep=bstep)
        cmd = [
            ffmpeg, "-y",
            "-i", self.input_path,
            # filter_complex outputs [_vout] for video; audio/subs from stream 0
            "-filter_complex", fc,
            "-map", "[_vout]",
            "-map", "0:a?", "-map", "0:s?", "-map", "0:t?",
            "-map_metadata", "0", "-map_chapters", "0",
            "-c:v:0", self.codec,
        ]
        cmd += self._quality_args()
        cmd += ["-c:a", "copy", "-c:s", "copy", "-c:t", "copy",
                "-progress", "pipe:1", self.output_path]
        return cmd
