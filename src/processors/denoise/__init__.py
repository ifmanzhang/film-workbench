"""降噪处理器子包。

历史上 :mod:`src.processors.denoise` 是一个文件，里面装了 FFmpeg 滤镜降噪
预设；:mod:`src.processors.denoise_vs` 是另一个文件，装 VapourSynth 路径；
:mod:`src.processors.denoise_factory` 负责按 ``params['algo']`` 派发。

现在合并成一个子包：

- :mod:`.ffmpeg`      — FFmpeg/NVENC 路径（hqdn3d / nlmeans / nlmeans_opencl / bm3d_basic）
- :mod:`.vapoursynth` — VapourSynth 路径（bm3d / vbm3d / knlm_cl / mvtools）
- :mod:`.factory`     — ``algo`` → 处理器派发；同时把 ``denoise`` op 注册到 registry

此 ``__init__.py`` 重导出全部对外符号，让 ``from src.processors.denoise import X``
保持原有调用方式可用。
"""
from __future__ import annotations

from .ffmpeg import (
    HQDN3D_PRESETS,
    NLMEANS_PRESET,
    NLMEANS_OPENCL_VF,
    FFMPEG_DENOISE_PRESETS,
    bm3d_basic_filter,
    bm3d_final_fc,
    Denoise,
)
from .vapoursynth import (
    _VPY_BM3D,
    _VPY_VBMD,
    _VPY_KNLM,
    _knlm_call,
    _vpy_mvtools,
    DenoiseVapourSynth,
)
from .factory import create_denoise_processor

__all__ = [
    # ffmpeg
    "HQDN3D_PRESETS",
    "NLMEANS_PRESET",
    "NLMEANS_OPENCL_VF",
    "FFMPEG_DENOISE_PRESETS",
    "bm3d_basic_filter",
    "bm3d_final_fc",
    "Denoise",
    # vapoursynth
    "_VPY_BM3D",
    "_VPY_VBMD",
    "_VPY_KNLM",
    "_knlm_call",
    "_vpy_mvtools",
    "DenoiseVapourSynth",
    # factory
    "create_denoise_processor",
]
