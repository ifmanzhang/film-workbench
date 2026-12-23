"""Factory that instantiates the correct denoise processor from a params dict."""
from __future__ import annotations

from src.processors.base import BaseProcessor
from src.processors.registry import register, BuildContext

_VS_ALGOS     = {"bm3d", "vbm3d", "knlm_cl", "mvtools"}
_PRESET_ALGOS = {"nlmeans", "nlmeans_opencl", "bm3d_basic", "bm3d_final"}


def create_denoise_processor(
    input_path: str,
    params: dict,
    duration_sec: float,
) -> BaseProcessor:
    """Return a ready-to-run processor for the denoise operation described by *params*.

    Routing:
      - VS algos (bm3d / vbm3d / knlm_cl / mvtools) → DenoiseVapourSynth
      - Preset algos (nlmeans / nlmeans_opencl / bm3d_basic / bm3d_final) → Denoise
      - hqdn3d (default) → Transcode with denoise_filter
    """
    algo   = params.get("algo", "hqdn3d")
    mp     = params.get("params", {})
    codec  = params.get("codec", "hevc_nvenc")
    cq     = params.get("cq", 26)

    if algo in _VS_ALGOS:
        from .vapoursynth import DenoiseVapourSynth
        return DenoiseVapourSynth(
            input_path=input_path,
            method=algo,
            method_params=mp,
            codec=codec,
            cq=cq,
            duration_sec=duration_sec,
        )

    if algo in _PRESET_ALGOS:
        from .ffmpeg import Denoise
        return Denoise(
            input_path=input_path,
            preset=algo,
            method_params=mp,
            codec=codec,
            cq=cq,
            duration_sec=duration_sec,
        )

    if algo != "hqdn3d":
        raise ValueError(f"未知降噪算法：{algo}")

    # hqdn3d — build Transcode with inline filter string
    ls = mp.get("ls", 4.0)
    cs = mp.get("cs", 3.0)
    lt = mp.get("lt", 6.0)
    ct = mp.get("ct", 4.5)
    from src.processors.transcode import Transcode
    return Transcode(
        input_path=input_path,
        codec=codec,
        cq=cq,
        duration_sec=duration_sec,
        denoise_filter=f"hqdn3d={ls}:{cs}:{lt}:{ct}",
    )


@register("denoise")
def _build_denoise(ctx: BuildContext) -> BaseProcessor:
    return create_denoise_processor(ctx.input_path, ctx.params, ctx.duration_sec)
